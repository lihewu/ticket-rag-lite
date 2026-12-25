"""SQLite 连接及 chunks / FTS5 同步写入。调用方负责关闭连接。"""
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import re
import sqlite3

from src.config import DB_PATH, SCHEMA_PATH
from src.sanitizer import sanitize
from src.segmenter import segment


def connect(db_path: Path | str = DB_PATH) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, isolation_level=None)
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        conn.row_factory = sqlite3.Row
        return conn
    except BaseException:
        conn.close()
        raise


def init_db(conn: sqlite3.Connection) -> None:
    """原地升级 2.1。DDL 与回填共用一个事务，不改 chunk ID、FTS 或向量。"""
    if conn.in_transaction:
        raise RuntimeError("禁止在事务中初始化知识库")
    with transaction(conn):
        columns = {r[1] for r in conn.execute("PRAGMA table_info(chunks)")}
        if columns:
            version = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
            if version and version[0] not in ("2.1", "2.2"):
                raise ValueError("不支持的数据库版本")
            for col in ("knowledge_key", "content_revision"):
                if col not in columns:
                    conn.execute(f"ALTER TABLE chunks ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
        # executescript 会隐式提交，逐句执行以确保失败可回滚。
        statement = ""
        for line in SCHEMA_PATH.read_text("utf-8-sig").splitlines(keepends=True):
            statement += line
            if sqlite3.complete_statement(statement):
                conn.execute(statement)
                statement = ""
        if statement.strip():
            raise ValueError("schema 不完整")
        for row in conn.execute("""SELECT * FROM files WHERE id IN
                (SELECT file_id FROM chunks WHERE knowledge_key='' OR content_revision='')""").fetchall():
            kid = None
            if row["doc_type"] in ("faq", "ticket", "config") and row["file_type"] == "md":
                from src.cleaner import read_text
                from src.parsers.md_parser import frontmatter
                path = Path(row["abs_path"])
                if path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == row["sha256"]:
                    kid = frontmatter(read_text(path))[0].get("knowledge_id")
            bind_knowledge(conn, row["id"], kid)


def bind_knowledge(conn, file_id, knowledge_id=None):
    """章节内按原文顺序聚合，避免修改其他章节后历史反馈丢失。"""
    _require_transaction(conn)
    doc = conn.execute("SELECT * FROM files WHERE id=?", (file_id,)).fetchone()
    rows = conn.execute(
        """SELECT title_path, content_hash FROM chunks WHERE file_id=?
           ORDER BY chunk_index, id""", (file_id,)).fetchall()
    distinct_titles = {r[0] for r in rows if r[0]}
    # 多章节 FAQ 合集（非 inbox://faqs/ 单条问答）沿用章节级 knowledge_key，保留精细反馈粒度。
    is_multi_chapter = doc["doc_type"] in ("manual", "script") or (
        doc["doc_type"] == "faq"
        and knowledge_id is None
        and not doc["rel_path"].startswith("inbox://faqs/")
        and len(distinct_titles) > 1
    )
    if not is_multi_chapter:
        if knowledge_id is not None and (not isinstance(knowledge_id, str)
                or not knowledge_id.strip() or sanitize(knowledge_id) != knowledge_id):
            raise ValueError("knowledge_id 无效")
        conn.execute("UPDATE chunks SET knowledge_key=?, content_revision=? WHERE file_id=?",
                     ((knowledge_id or doc["rel_path"]).strip(), doc["sha256"], file_id))
        return
    chapters = {}
    for r in rows:
        chapters.setdefault(r[0], hashlib.sha256()).update(r[1].encode())
    for title, digest in chapters.items():
        key = doc["rel_path"] + ("#" + title if title else "")
        conn.execute("""UPDATE chunks SET knowledge_key=?, content_revision=?
                        WHERE file_id=? AND title_path=?""", (key, digest.hexdigest(), file_id, title))


def bump(conn, key):
    _require_transaction(conn)
    conn.execute("UPDATE meta SET value=value+1 WHERE key=?", (key,))


class ExclusionConflictError(RuntimeError):
    """重切片后仍疑似包含已排除正文，阻止其未经确认重新上线。"""


def normalize_for_exclusion(text):
    return re.sub(r"\s+", "", text or "").lower()


def _bigrams(text):
    return {text[i:i + 2] for i in range(max(0, len(text) - 1))}


def verify_exclusions_after_write(conn, file_id, rel_path):
    """文件重新解析/重切片后，核对有效排除规则仍然可唯一对应或确认风险正文已移除。

    规则按 (rel_path, content_hash) 精确匹配。若同一文件重切片后旧哈希不再存在：
      - 新正文中仍能找到旧正文（包含、合并或高相似）时阻止提交；
      - 旧正文已从来源中消失时允许提交，规则保持休眠。
    """
    _require_transaction(conn)
    rules = conn.execute(
        """SELECT id, content_hash, normalized_content, location FROM chunk_exclusions
           WHERE active=1 AND rel_path=?""", (rel_path,)).fetchall()
    if not rules:
        return
    new_rows = conn.execute(
        "SELECT content_hash, content FROM chunks WHERE file_id=? ORDER BY chunk_index, id",
        (file_id,)).fetchall()
    new_hashes = {r["content_hash"] for r in new_rows}
    combined = "".join(normalize_for_exclusion(r["content"]) for r in new_rows)
    new_bigrams = _bigrams(combined)
    for rule in rules:
        if rule["content_hash"] in new_hashes:
            continue
        old = normalize_for_exclusion(rule["normalized_content"])
        if not old:
            raise ExclusionConflictError(
                f"排除规则 #{rule['id']} 无法在重切片后确认，已阻止提交: {rel_path}")
        if old in combined:
            raise ExclusionConflictError(
                f"重切片后仍包含已排除正文（规则 #{rule['id']}），已阻止提交: {rel_path}")
        old_bigrams = _bigrams(old)
        if len(old) >= 40 and old_bigrams:
            overlap = len(old_bigrams & new_bigrams) / len(old_bigrams)
            if overlap >= 0.6:
                raise ExclusionConflictError(
                    f"重切片后与已排除正文高度相似（规则 #{rule['id']}），已阻止提交: {rel_path}")


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


def _require_transaction(conn: sqlite3.Connection) -> None:
    if not conn.in_transaction:
        raise RuntimeError("请在 with transaction(conn) 中同步更新 chunks 和 chunks_fts")


def insert_chunk(
    conn: sqlite3.Connection, file_id: int, chunk_index: int, content: str, *,
    defer_binding: bool = False, title_path: str = "", location: str = "", images: Sequence[str] = (),
) -> int:
    """正文应已完成格式清洗与整文脱敏。写入前再次检查，哈希只取脱敏正文。"""
    _require_transaction(conn)
    content = sanitize(content)
    title_path = sanitize(title_path)
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
    row = conn.execute(
        """INSERT INTO chunks
           (file_id, chunk_index, title_path, location, content, content_hash, images_json,
            doc_type, product, version, component)
           SELECT id, ?, ?, ?, ?, ?, ?, doc_type, product, version, component
           FROM files WHERE id = ? RETURNING id""",
        (chunk_index, title_path, sanitize(location), content, digest,
         json.dumps([sanitize(image) for image in images], ensure_ascii=False), file_id),
    ).fetchone()
    if row is None:
        raise ValueError("文件尚未登记")
    chunk_id = row["id"]
    conn.execute(
        "INSERT INTO chunks_fts(rowid, segmented_title, segmented_content) VALUES (?, ?, ?)",
        (chunk_id, segment(title_path), segment(content)),
    )
    if not defer_binding:
        bind_knowledge(conn, file_id)
    return chunk_id


def delete_chunks(conn: sqlite3.Connection, file_id: int) -> None:
    _require_transaction(conn)
    conn.execute(
        "DELETE FROM chunks_fts WHERE rowid IN (SELECT id FROM chunks WHERE file_id = ?)",
        (file_id,),
    )
    conn.execute("DELETE FROM chunks WHERE file_id = ?", (file_id,))


def delete_file(conn: sqlite3.Connection, file_id: int) -> None:
    delete_chunks(conn, file_id)
    conn.execute("DELETE FROM files WHERE id = ?", (file_id,))
