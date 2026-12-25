"""本地增量入库。只有显式 --embed 才会向配置的服务发送脱敏正文。"""
import argparse
from contextlib import closing
import hashlib
import json
from pathlib import Path

from src import db, risk_guard
from src.cleaner import read_text
from src.config import DB_PATH, INBOX_DIR, LOG_DIR, settings
from src.parsers import PARSERS
from src.parsers.md_parser import frontmatter
from src.sanitizer import sanitize


def scan(root: Path, scheme: str):
    if not root.is_dir():
        raise FileNotFoundError(f"{scheme} 根目录不可访问，已取消同步")
    for path in sorted(root.iterdir()):
        yield from _visit(root, path, scheme)


def _visit(root, path, scheme):
    rel = path.relative_to(root).as_posix()
    if path.is_symlink() or settings.is_ignored(rel) or not path.resolve().is_relative_to(root.resolve()):
        return
    if path.is_dir():
        for child in sorted(path.iterdir()):
            yield from _visit(root, child, scheme)
    elif path.suffix.lower() in PARSERS and not path.name.startswith("~$"):
        yield f"{scheme}://{rel}", path


def metadata(rel, values):
    if rel.startswith(("inbox://faqs/", "inbox://tickets/")):
        if not rel.lower().endswith(".md") or not {"doc_type", "product"} <= values.keys():
            raise ValueError("FAQ 与工单必须使用含 doc_type、product 的 Markdown 模板")
    fields = settings.resolve_metadata(rel, values)
    if rel.startswith("inbox://faqs/helpdesk/"):
        product, _, filename = rel.removeprefix("inbox://faqs/helpdesk/").partition("/")
        if not filename or fields["product"] != product or fields["doc_type"] != "faq":
            raise ValueError("服务台 FAQ 目录与 Frontmatter 产品或文档类型不一致")
    for key in ("version", "component"):
        if not isinstance(fields[key], str):
            raise ValueError(f"{key} 必须是字符串")
        fields[key] = sanitize(fields[key])
    return fields


def validate_inbox(root=INBOX_DIR):
    count = 0
    for rel, path in scan(root, "inbox"):
        values = frontmatter(read_text(path))[0] if path.suffix.lower() == ".md" else {}
        metadata(rel, values)
        count += 1
    return count


def ingest(conn, corpus=None, inbox=INBOX_DIR, *, rebuild=False, logs=LOG_DIR, only=None):
    if only is None:
        sources = dict(scan(corpus or settings.corpus_root, "corpus"))
        sources.update(scan(inbox, "inbox"))
    else:
        # 放行草稿时仅处理本次批准的文件，不同步其他目录或删除旧资料。
        sources = {rel: path for rel, path in scan(inbox, "inbox") if rel in only}
        if sources.keys() != set(only):
            raise ValueError("未找到已批准文件")
    existing = {r["rel_path"]: r for r in conn.execute("SELECT * FROM files")}
    removed = set(existing) - sources.keys() if only is None else set()
    relocated = []
    pending = []
    audit = []
    for rel, path in sources.items():
        with path.open("rb") as stream:
            sha = hashlib.file_digest(stream, "sha256").hexdigest()
        old = existing.get(rel)
        # 相对路径和内容均未变时，迁移根目录只需刷新物理路径。
        if old and old["sha256"] == sha and not rebuild:
            if old["abs_path"] != str(path):
                relocated.append((str(path), old["id"]))
            continue
        parsed = PARSERS[path.suffix.lower()](path, rel)
        fields = metadata(rel, parsed.metadata)
        if not parsed.chunks:
            if old:
                removed.add(rel)
            continue
        pending.append((rel, path, sha, fields, parsed.chunks))
        audit.extend({"file": rel, "line": n, "rule": kind} for n, kind in parsed.hits)

    # 整轮解析和校验成功后才替换历史记录，任一写入失败整批回滚。
    applied = []
    quarantined_chunks = 0
    reported_chunks = 0
    with db.transaction(conn):
        conn.executemany("UPDATE files SET abs_path=? WHERE id=?", relocated)
        for rel in removed:
            db.delete_file(conn, existing[rel]["id"])
        for rel, path, sha, fields, chunks in pending:
            plan = risk_guard.classify_incoming(conn, rel, chunks)
            file_type = path.suffix[1:].lower()
            for item in plan["quarantined"]:
                risk_guard.record_candidate(
                    conn, rel_path=rel, source_path=str(path), source_sha256=sha, file_type=file_type,
                    product=fields["product"], version=fields["version"], doc_type=fields["doc_type"],
                    title_path=item["title_path"], location=item["location"],
                    content_hash=item["content_hash"], normalized_hash=item["normalized_hash"],
                    content=item["content"], matched_fingerprint_id=item["matched_fingerprint_id"],
                    match_type=item["match_type"], disposition="pending_review", reason=item["reason"])
                quarantined_chunks += 1
            for item in plan["reported"]:
                risk_guard.record_candidate(
                    conn, rel_path=rel, source_path=str(path), source_sha256=sha, file_type=file_type,
                    product=fields["product"], version=fields["version"], doc_type=fields["doc_type"],
                    title_path=item["title_path"], location=item["location"],
                    content_hash=item["content_hash"], normalized_hash=item["normalized_hash"],
                    content=item["content"], matched_fingerprint_id=item["matched_fingerprint_id"],
                    match_type=item["match_type"], disposition="reported", reason=item["reason"])
                reported_chunks += 1
            publish = plan["publish"]
            if not publish:
                # 全部新增片段命中已审批风险指纹：不创建空文件，也不覆盖既有安全版本。
                continue
            file_id = conn.execute(
                """INSERT INTO files(rel_path, abs_path, file_type, doc_type, product, version,
                                      component, sha256, mtime, updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,CURRENT_TIMESTAMP)
                   ON CONFLICT(rel_path) DO UPDATE SET abs_path=excluded.abs_path,
                     doc_type=excluded.doc_type, product=excluded.product, version=excluded.version,
                     component=excluded.component, sha256=excluded.sha256, mtime=excluded.mtime,
                     updated_at=excluded.updated_at RETURNING id""",
                (rel, str(path), file_type, fields["doc_type"], fields["product"],
                 fields["version"], fields["component"], sha, path.stat().st_mtime)
            ).fetchone()[0]
            db.delete_chunks(conn, file_id)
            for index, chunk in enumerate(publish):
                db.insert_chunk(conn, file_id, index, chunk.content, title_path=chunk.title_path,
                                location=chunk.location, images=chunk.images, defer_binding=True)
                risk_guard.mark_published(
                    conn, rel, hashlib.sha256(sanitize(chunk.content).encode("utf-8")).hexdigest())
            db.bind_knowledge(conn, file_id, fields.get("knowledge_id"))
            db.verify_exclusions_after_write(conn, file_id, rel)
            applied.append(rel)
        if applied or removed:
            db.bump(conn, "index_version")
    if audit:
        logs.mkdir(exist_ok=True, parents=True)
        with (logs / "redactions.jsonl").open("a", encoding="utf-8") as stream:
            for row in audit:
                stream.write(json.dumps(row, ensure_ascii=False) + "\n")
    added = sum(rel not in existing for rel in applied)
    return {"updated": len(applied), "added": added, "modified": len(applied) - added,
            "relocated": len(relocated), "removed": len(removed),
            "quarantined_chunks": quarantined_chunks, "reported_chunks": reported_chunks,
            "files": conn.execute("SELECT count(*) FROM files").fetchone()[0],
            "chunks": conn.execute("SELECT count(*) FROM chunks").fetchone()[0]}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--rebuild", action="store_true", help="重新解析全部文档")
    parser.add_argument("--embed", action="store_true", help="联网补齐缺失向量")
    args = parser.parse_args()
    if args.embed and not settings.embedding_api_key:
        parser.error("请在本地 .env 填写 EMBEDDING_API_KEY")
    with closing(db.connect(DB_PATH)) as conn:
        db.init_db(conn)
        stats = ingest(conn, rebuild=args.rebuild)
        print("新增 {added}，更新 {modified}，路径变更 {relocated}，移除 {removed}。"
              "共 {files} 份文档，{chunks} 个片段。".format(**stats))
        if args.embed:
            from src.embedder import Embedder
            print(f"新增向量 {Embedder().populate(conn)} 条。")


if __name__ == "__main__":
    main()
