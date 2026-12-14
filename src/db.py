"""SQLite 连接及 chunks / FTS5 同步写入。调用方负责关闭连接。"""
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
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
    # executescript 会先提交已有事务，故仅在独立连接初始化阶段调用。
    if conn.in_transaction:
        raise RuntimeError("禁止在事务中初始化知识库")
    schema = SCHEMA_PATH.read_text(encoding="utf-8-sig")
    try:
        conn.executescript("BEGIN IMMEDIATE;\n" + schema + "\nCOMMIT;")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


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
    title_path: str = "", location: str = "", images: Sequence[str] = (),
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
