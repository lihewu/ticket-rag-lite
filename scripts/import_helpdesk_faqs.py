"""离线转换飞书服务台问答。默认仅估算，绝不调用 Embedding 接口。"""
import argparse
from collections import Counter
from contextlib import closing, nullcontext
from dataclasses import dataclass
import hashlib
import html
import json
from math import ceil
from pathlib import Path
import re
import unicodedata

import yaml

from eval.health_check import load_questions
from src import db
from src.config import DB_PATH, EVAL_DIR, INBOX_DIR, PROJECT_ROOT, settings
from src.ingest import metadata
from src.parsers.md_parser import parse_markdown
from src.sanitizer import MASK, embedding_text, sanitize, scrub_helpdesk

PRODUCTS = {"aisiam6": ("AISIAM6.0", "AISIAM"), "老版本4A": ("老版本4A", "老版本4A"),
            "AISCSA6.0": ("AISCSA6.0", "AISCSA6.0")}
PREFIX = "faqs/helpdesk"
REVIEW = PROJECT_ROOT / ".faq_review"
REGIONS = re.compile(
    r"(?:黑龙江|内蒙古|新疆|西藏|宁夏|广西|北京|天津|上海|重庆|河北|山西|辽宁|吉林|江苏|浙江|安徽|"
    r"福建|江西|山东|河南|湖北|湖南|广东|海南|四川|贵州|云南|陕西|甘肃|青海|台湾|香港|澳门)"
    r"(?:省|市|壮族自治区|维吾尔自治区|回族自治区|自治区|特别行政区)?")
CUSTOMERS = re.compile(
    r"(?:客户(?:名称|名)?|局点|省份|现场名称)\s*(?:是|为|[:=])\s*[^\s,。;、]+"
    r"|[\u4e00-\u9fffA-Za-z0-9]{0,16}(?:有限公司|分公司|集团|省公司|电信|移动|联通|广电|"
    r"铁塔|银行|人寿|保险|能源|电网|烟草|石油|石化|运营商|研究院|分行|营业厅|公司|客户)"
    r"|(?:联系人|负责人|对接人|联系|咨询|请找)\s*[:=]?\s*[\u4e00-\u9fffA-Za-z]{2,12}")
IDENTIFIERS = re.compile(
    r"(?:主?账[户号]|帐号|用户名|登录名|口令|密码|密钥|工号|姓名)\s*(?:是|为|[:=])?\s*"
    r"(?:\"[^\"\n]*\"|'[^'\n]*'|[^\s,。;、]+)"
    r"|(?<![a-z])(?:user(?:name)?|account|login|uid|pass|pwd|secret|token|password)"
    r"""['"]?\s*[:=]\s*(?:"[^"\n]*"|'[^'\n]*'|[^\s,;。]+)"""
    r"|(?:[a-f0-9]{0,4}:){2,7}[a-f0-9]{0,4}|(?<!\d)\d{7,}(?!\d)"
    r"|(?:[a-z0-9-]+\.)+(?:com|cn|net|org|local|internal|corp|io)(?![a-z])"
    r"|(?<![a-z0-9_])(?:root|admin|administrator)(?![a-z0-9_])"
    r"|(?<![a-z0-9_])[a-z0-9_.-]+:[a-z0-9_!@$%#.-]{4,}(?![a-z0-9_])"
    r"|(?:\d+\.){3}\d+|(?:\w+\s+)?(?:老师|同事)(?:\s|$)", re.I)


def normalize(text):
    text = unicodedata.normalize("NFKC", html.unescape(text))
    return scrub_helpdesk(text)


def redact(text, names=()):
    text = normalize(text)
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.I)
    text = re.sub(r"</?[a-zA-Z][^>\n]*>", "", text)
    for name in names:
        text = re.sub(re.escape(name), MASK, text, flags=re.I)
    # 先整体处理含 @ 的复合凭据，防止局部遮盖后余下密码片段。
    text = sanitize(text)
    text = re.sub(r"(?i)(?:[a-z][\w+.-]*://)[^\s，。<>\"']+", MASK, text)
    text = re.sub(r"(?i)(?:客户(?:名(?:称)?)?|局点|省份)\s*[:=]?\s*[a-z0-9_-]+", MASK, text)
    text = embedding_text(text)
    for rule in REGIONS, CUSTOMERS, IDENTIFIERS:
        text = rule.sub(MASK, text)
    # 不能让富文本构造 Markdown 图片、标题、代码围栏或 Frontmatter。
    text = re.sub(r"!\[.*?\]\(.*?\)", MASK, text)
    text = re.sub(r"(?m)^\s*(?:#+|\x60{3,}|~{3,}|---+)", "", text)
    return scrub_helpdesk(sanitize(text)).strip()


def plain_answer(item):
    # 同一凭据可能跨多个文本节点。保留节点自带换行，拼接后统一脱敏。
    nodes = item.get("answer_richtext") or []
    if not nodes:
        return item.get("answer") or ""
    if not any(n.get("type") == "text" and n.get("content", "").strip() for n in nodes):
        return ""  # 仅链接或图片无法独立回答
    return "".join(n.get("content", "") if n["type"] == "text" else
                   n.get("text", "") if n["type"] == "hyperlink" else "" for n in nodes)


def faq_id(product, question):
    normalized = unicodedata.normalize("NFKC", embedding_text(question)).casefold()
    key = re.sub(r"[\W_]+", "", normalized)
    return "FAQ-" + hashlib.sha256(f"{product}\n{key}".encode()).hexdigest()[:20]


@dataclass(frozen=True)
class FAQ:
    key: str
    product: str
    question: str
    answer: str

    @property
    def path(self):
        return f"{PREFIX}/{self.product}/{self.key}.md"

    def markdown(self):
        fields = dict(doc_type="faq", product=self.product, version="all", component="helpdesk")
        header = yaml.safe_dump(fields, allow_unicode=True, sort_keys=False)
        return f"---\n{header}---\n\n# {self.question}\n\n问题：{self.question}\n\n解答：{self.answer}\n"


def read_exports(source, extra=()):
    entries = []
    names = {normalize(word.strip()) for word in extra if word.strip()}
    snapshots = {}
    for path in sorted(source.glob("*_faqs_*.json")):
        prefix = path.name.split("_faqs_")[0]
        if prefix not in PRODUCTS:
            continue
        if prefix in snapshots:
            raise ValueError("同一产品存在多份导出，请指定仅含各产品单个快照的目录")
        snapshots[prefix] = path
    if not snapshots:
        raise ValueError("未找到支持的服务台导出，请检查 --source")
    for prefix, path in snapshots.items():
        category, product = PRODUCTS[prefix]
        data = json.loads(path.read_text("utf-8-sig"))
        if not isinstance(data, dict) or not isinstance(data.get("items"), list):
            raise ValueError("无效的服务台导出结构")
        items = data["items"]
        if data.get("total_exported", len(items)) != len(items):
            raise ValueError("导出总数不符")
        for item in items:
            if item.get("effective_status") != "EFFECTIVE":
                continue
            if not item.get("categories") or item["categories"][0].get("name") != category:
                raise ValueError("产品文件与一级分类不匹配")
            for field in ("create_user", "update_user"):
                name = (item.get(field) or {}).get("name")
                if name:
                    names.add(normalize(name))
            entries.append((product, item))
    return entries, sorted(names, key=lambda n: (-len(n), n))


def usable(text):
    return bool(re.search(r"[A-Za-z0-9\u4e00-\u9fff]", text.replace(MASK, "")))


def prepare(source, reserved, percent=0, extra=()):
    if not 0 <= percent <= 100:
        raise ValueError("抽样百分比应在 0–100 之间")
    entries, names = read_exports(source, extra)
    stats = Counter(active=len(entries))
    candidates = {}
    held = set()
    conflicts = set()
    for product, item in entries:
        raw = item["question"]
        key = faq_id(product, raw)
        if key in reserved or int(key[4:], 16) % 100 < percent:
            held.add(key)
        question = " ".join(redact(raw, names).split())
        # 纯联络类回复可能只有一个无法从人员元数据识别的姓名，不保留原答。
        contact = re.search(r"联系谁|找谁|谁负责|对接人|联系人", normalize(raw))
        answer = MASK if contact else redact(plain_answer(item), names)
        if not usable(question) or not (usable(answer) or (contact and key in held)):
            stats["empty"] += 1
            continue
        faq = FAQ(key, product, question, answer)
        if key in candidates:
            stats["duplicates"] += 1
            if candidates[key].answer != answer:
                conflicts.add(key)
        else:
            candidates[key] = faq

    # 同产品中，即使题干有轻微变化，完全相同的答案也随样本一起留出。
    withheld = {(f.product, f.answer) for f in candidates.values() if f.key in held}
    documents, samples = [], []
    for faq in sorted(candidates.values(), key=lambda f: f.key):
        if faq.key in conflicts:
            stats["conflicts"] += 1
        elif faq.key in held or (faq.product, faq.answer) in withheld:
            samples.append(faq)
        else:
            documents.append(faq)
    stats.update(reserved_matches=len(held & reserved), held_out=len(samples), documents=len(documents))
    return documents, samples, stats


def estimate(documents, conn):
    """与 parse_markdown、insert_chunk、Embedder.populate 共用解析与缓存口径。"""
    cached = set()
    existing = {}
    if conn is not None:
        cached = {r[0] for r in conn.execute(
            "SELECT content_hash FROM chunk_embeddings WHERE embedding_model=?",
            (settings.embedding_model,))}
        existing = dict(conn.execute(
            "SELECT f.rel_path,count(c.id) FROM files f LEFT JOIN chunks c ON c.file_id=f.id "
            "WHERE f.rel_path LIKE 'inbox://faqs/helpdesk/%' GROUP BY f.id"))
    hashes = set()
    chunks = 0
    for faq in documents:
        rel = "inbox://" + faq.path
        parsed = parse_markdown(faq.markdown(), rel)
        metadata(rel, parsed.metadata)
        chunks += len(parsed.chunks)
        for chunk in parsed.chunks:
            hashes.add(hashlib.sha256(sanitize(chunk.content).encode()).hexdigest())
    missing = len(hashes - cached)
    return dict(chunks=chunks, net_chunks=chunks - sum(existing.values()), missing_vectors=missing,
                batch_size=settings.embedding_batch_size, batches=ceil(missing / settings.embedding_batch_size))


def review_text(records):
    return "".join(json.dumps(vars(f), ensure_ascii=False, sort_keys=True) + "\n" for f in records)


def publish(documents, digest, inbox=INBOX_DIR, review=REVIEW):
    preview = review_text(documents).encode()
    if (not documents or hashlib.sha256(preview).hexdigest() != digest
            or (review / "preview.jsonl").read_bytes() != preview):
        raise ValueError("复核摘要或内容不一致，请重新预览并确认脱敏")
    root = inbox / PREFIX
    if not root.resolve().is_relative_to(inbox.resolve()):
        raise ValueError("输出目录越界")
    outputs = {inbox / f.path: f.markdown().encode() for f in documents}
    if set(root.rglob("*.md")) - outputs.keys():
        raise ValueError("存在本轮未包含的旧 FAQ，请先人工核对下线、留出或缺失的产品")
    for path, content in outputs.items():
        if not path.resolve().is_relative_to(root.resolve()):
            raise ValueError("输出目录越界")
        if path.exists() and path.read_bytes() != content:
            raise ValueError("已有同题不同内容，禁止静默覆盖，请人工复核")
    for path, content in outputs.items():
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as stream:
                stream.write(content)


def reserved_ids():
    keys = {q["id"] for q in load_questions(EVAL_DIR / "eval_real_faqs.jsonl")}
    # 人工识别的同义题，只保存摘要，避免把换个问法的同一故障放回训练资料。
    return keys.union((EVAL_DIR / "faq_holdout_ids.txt").read_text("utf-8").splitlines())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=settings.corpus_root / "_feishu_exports")
    parser.add_argument("--redactions", type=Path, help="本地补充敏感词，每行一个")
    parser.add_argument("--holdout-percent", type=int, default=0, help="按稳定题号额外留出的百分比")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--preview", action="store_true", help="在忽略目录 .faq_review 生成离线复核文件")
    group.add_argument("--write", metavar="SHA256", help="复核通过后按预览摘要生成 Markdown")
    args = parser.parse_args()
    reserved = reserved_ids()
    extra = args.redactions.read_text("utf-8-sig").splitlines() if args.redactions else []
    documents, samples, stats = prepare(args.source, reserved, args.holdout_percent, extra)
    with closing(db.connect()) if DB_PATH.exists() else nullcontext(None) as conn:
        stats.update(estimate(documents, conn))
    print(dict(stats))
    print("各产品文档数", dict(Counter(f.product for f in documents)))
    if args.preview:
        REVIEW.mkdir(exist_ok=True)
        preview = review_text(documents).encode()
        (REVIEW / "preview.jsonl").write_bytes(preview)
        (REVIEW / "holdout.jsonl").write_bytes(review_text(samples).encode())
        print("请离线核查客户别名、人员、账号等，必要时补充 --redactions 后重新预览。")
        print("SHA256", hashlib.sha256(preview).hexdigest())
    if args.write:
        publish(documents, args.write)
        print("仅已生成 Markdown，尚未执行入库或向量化。")


if __name__ == "__main__":
    main()
