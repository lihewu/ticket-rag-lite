"""用扩库标签离线复评全库和已知产品范围。只输出汇总、题号和状态。"""
from contextlib import closing
from datetime import datetime
import hashlib
import json

from eval.calibrate_faqs import DATASET
from eval.health_check import load_questions, stale
from eval.run_eval import evaluate
from scripts.import_helpdesk_faqs import PREFIX, REVIEW, reserved_ids
from src import db
from src.bot_policy import ticket_filters
from src.config import DB_PATH, EVAL_DIR, settings
from src.embedder import Embedder
from src.retriever import Retriever

LABELS = EVAL_DIR / "expanded_labels.json"


class CacheOnly(Embedder):
    def request(self, texts, *, retry=False):
        raise RuntimeError("缺少查询缓存，离线评测不会请求外部服务")


def build_questions(conn, original, labels, reserved):
    by_id = {item["id"]: item for item in labels}
    ids = {q["id"] for q in original}
    if len(by_id) != len(labels) or len(ids) != len(original) or ids != by_id.keys():
        raise ValueError("扩库标签与题号未一一对应")
    active = {row[0] for row in conn.execute(
        "SELECT rel_path FROM files WHERE doc_type='faq' AND status='active'")}
    if any(path.rsplit("/", 1)[-1].removesuffix(".md") in reserved for path in active):
        raise ValueError("留出题已进入知识库，不能继续评测")
    questions = []
    for q in original:
        label = by_id[q["id"]]
        refs = list(q["expected_sources"])
        product = label["product"]
        filters = ticket_filters(product)
        if faq := label.get("faq"):
            path = f"inbox://{PREFIX}/{product}/{faq['key']}.md"
            matches = conn.execute(
                """SELECT DISTINCT c.title_path FROM files f JOIN chunks c ON c.file_id=f.id
                   WHERE f.status='active' AND f.rel_path=? AND f.product=? AND c.product=?
                   AND f.doc_type='faq' AND c.doc_type='faq' AND f.sha256=?""",
                (path, product, product, faq["sha256"])).fetchall()
            if len(matches) != 1 or not matches[0][0]:
                raise ValueError(f"{q['id']} 的 FAQ 已变更或失效，请重新核对证据")
            refs.append({"rel_path": path, "title_path": matches[0][0]})
        points = label.get("answer_points", q["answer_points"])
        if label["should_abstain"] is not (not refs) or bool(points) != bool(refs):
            raise ValueError("拒答标签与来源、答案要点不一致")
        questions.append(dict(q, expected_sources=refs, answer_points=points,
                              should_abstain=label["should_abstain"], filters=filters))
    if stale(conn, questions):
        raise ValueError("原部署资料章节失效，请复核")
    return questions


def digest(data):
    return hashlib.sha256(data).hexdigest()


def compare(engine, questions, top_k=5):
    report = {}
    for scope in ("all", "product"):
        items = questions if scope == "product" else [dict(q, filters={}) for q in questions]
        report[scope] = {}
        for mode in ("bm25", "vector", "hybrid"):
            result = evaluate(engine, items, mode, top_k)
            if not result["available"]:
                raise RuntimeError("向量检索降级，未生成评测报告")
            result["top1"] = sum(row["rank"] == 1 for row in result["details"])
            if mode != "hybrid":
                del result["details"]
            report[scope][mode] = result
    return report


def run():
    if not DB_PATH.is_file():
        raise FileNotFoundError("请先准备本地知识库")
    labels = json.loads(LABELS.read_text("utf-8-sig"))
    with closing(db.connect()) as conn:
        conn.execute("PRAGMA query_only=ON")
        conn.execute("BEGIN")
        questions = build_questions(conn, load_questions(DATASET), labels, reserved_ids())
        hashes = sorted({r[0] for r in conn.execute("SELECT sha256 FROM files WHERE status='active'")})
        params = dict(retrieval=settings.retrieval, top_k=5, scopes=["all", "product"])
        result = compare(Retriever(conn, CacheOnly()), questions, params["top_k"])

    # 标题含本地 FAQ 文本。仅用脱敏题号和摘要定位 Git 内的复核记录。
    local = "".join(json.dumps(q, ensure_ascii=False) + "\n" for q in questions).encode()
    REVIEW.mkdir(exist_ok=True)
    (REVIEW / "eval_expanded.jsonl").write_bytes(local)
    report = {**params, "fingerprint": {
        "parameters": digest(json.dumps(params, sort_keys=True).encode()),
        "embedding_model": settings.embedding_model,
        "corpus": digest("".join(hashes).encode()),
        "questions": digest(local),
        "labels": digest(LABELS.read_bytes()),
    }, **result}
    target = EVAL_DIR / "results" / datetime.now().strftime("expanded-%Y%m%d-%H%M%S-%f.json")
    target.parent.mkdir(exist_ok=True)
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    for scope, modes in result.items():
        for mode, stats in modes.items():
            print(scope, mode, {k: v for k, v in stats.items() if k != "details"})
    return target


if __name__ == "__main__":
    print(run())
