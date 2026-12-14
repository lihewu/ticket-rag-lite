"""场景 A 只在部署资料上比较 RRF 与拒答门槛。运行 python -m eval.calibrate_faqs。"""
from datetime import datetime
import hashlib
import json

from eval.health_check import load_questions, stale
from eval.run_eval import evaluate
from src.config import EVAL_DIR, settings
from src.retriever import get_retriever
from src.sanitizer import embedding_text

DATASET = EVAL_DIR / "eval_real_faqs.jsonl"


def summarize(questions, result, low, high):
    pairs = list(zip(questions, result["details"], strict=True))
    positive = [r for q, r in pairs if not q["should_abstain"]]
    negative = [r for q, r in pairs if q["should_abstain"]]

    def accepted(row):
        score = row["confidence"]
        return score >= low if score is not None else row["status"] != "no_match"

    strong = [r for _, r in pairs if r["confidence"] is not None and r["confidence"] >= high]
    return {
        "top1": sum(r["rank"] == 1 for r in positive),
        "top5": sum(bool(r["rank"]) for r in positive),
        "accepted_top5": sum(bool(r["rank"]) and accepted(r) for r in positive),
        "false_refusals": sum(not accepted(r) for r in positive),
        "false_matches": sum(accepted(r) for r in negative),
        "high": len(strong),
        "high_top1": sum(r["rank"] == 1 for r in strong),
        "high_out_of_scope": sum(r in strong for r in negative),
    }


def run():
    engine = get_retriever()
    questions = load_questions(DATASET)
    files = engine.conn.execute(
        "SELECT rel_path,sha256 FROM files WHERE status='active' ORDER BY rel_path").fetchall()
    if len(files) != 9 or any(not path.startswith("corpus://") for path, _ in files):
        raise ValueError("场景 A 需要原始 9 份资料，请勿混入 FAQ 或其他增量资料")
    if not questions or stale(engine.conn, questions):
        raise ValueError("评测集或来源失效")
    if any(embedding_text(q["question"]) != q["question"] for q in questions):
        raise ValueError("评测题须先完成脱敏")
    low = settings.retrieval["thresholds"]["t_low"]
    high = settings.retrieval["thresholds"]["t_high"]
    modes = {"bm25": None, "vector": None, "hybrid-1": 1, "hybrid-20": 20, "hybrid-60": 60}
    params = dict(retrieval=settings.retrieval, top_k=5, modes=modes)
    report = {**params, "fingerprint": {
        "parameters": hashlib.sha256(json.dumps(params, sort_keys=True).encode()).hexdigest(),
        "corpus": hashlib.sha256("".join(sorted(h for _, h in files)).encode()).hexdigest(),
        "questions": hashlib.sha256(DATASET.read_bytes()).hexdigest(),
        "embedding_model": settings.embedding_model,
    }}
    # 独立 CLI 进程，退出或异常时恢复设置，始终不写配置文件。
    rrf = settings.retrieval["rrf"]
    original = rrf["k"]
    try:
        for name, k in modes.items():
            rrf["k"] = original if k is None else k
            result = evaluate(engine, questions, name.split("-")[0], 5)
            if not result["available"]:
                raise RuntimeError("向量检索降级，取消本次比较")
            result["counts"] = summarize(questions, result, low, high)
            if k is not None:
                result["sweep"] = [
                    dict(t_low=a, t_high=b, **summarize(questions, result, a, b))
                    for a, b in [(v, high) for v in (0.55, 0.58, 0.60, 0.62, 0.65, 0.68)]
                    + [(low, v) for v in (0.70, 0.72, 0.78, 0.80)] if a < b]
            report[name] = result
            print(name, result["counts"], "MRR", round(result["mrr"], 4))
    finally:
        rrf["k"] = original
    target = EVAL_DIR / "results" / datetime.now().strftime("faq-%Y%m%d-%H%M%S-%f.json")
    target.parent.mkdir(exist_ok=True)
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return target


if __name__ == "__main__":
    print(run())
