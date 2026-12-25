from contextlib import closing
import hashlib
import sqlite3

import pytest

from src import db


@pytest.fixture
def conn(tmp_path):
    with closing(db.connect(tmp_path / "test.sqlite")) as connection:
        db.init_db(connection)
        db.init_db(connection)
        yield connection


def register(conn, name):
    return conn.execute(
        """INSERT INTO files(rel_path, abs_path, file_type, doc_type, sha256, mtime, updated_at)
           VALUES (?, ?, 'md', 'manual', 'test', 0, 'now')""", (name, name)
    ).lastrowid


def test_connection_and_schema(conn):
    assert conn.isolation_level is None and not conn.in_transaction
    for pragma, expected in [("foreign_keys", 1), ("journal_mode", "wal"), ("busy_timeout", 5000)]:
        assert conn.execute(f"PRAGMA {pragma}").fetchone()[0] == expected
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master")}
    assert {"files", "meta", "chunks", "chunks_fts", "chunk_embeddings", "query_embeddings"} <= tables
    with db.transaction(conn):
        with pytest.raises(RuntimeError):
            db.init_db(conn)
        assert conn.in_transaction
    with pytest.raises(RuntimeError):
        db.delete_file(conn, 1)


def test_sync_and_rollback(conn):
    with db.transaction(conn):
        file_id = register(conn, "one")
        cid = db.insert_chunk(conn, file_id, 0, "登录 iam_imc pwd=sample", title_path="token=sample")
        other = register(conn, "two")
        db.insert_chunk(conn, other, 0, "保留")
    row = conn.execute("SELECT * FROM chunks WHERE id=?", (cid,)).fetchone()
    assert row["content_hash"] == hashlib.sha256(row["content"].encode()).hexdigest()
    assert "sample" not in row["content"] + row["title_path"]
    assert row["doc_type"] == "manual"

    def matches(term):
        return [r[0] for r in conn.execute(
            "SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH ?", (term,))]

    assert matches("iam_imc") == [cid] and not matches("sample")
    with pytest.raises(sqlite3.IntegrityError):
        with db.transaction(conn):
            db.delete_file(conn, file_id)
            register(conn, "two")
    assert matches("iam_imc") == [cid]
    with db.transaction(conn):
        db.delete_chunks(conn, file_id)
        assert not matches("iam_imc")
        db.insert_chunk(conn, file_id, 0, "新版")
        db.delete_file(conn, file_id)
    assert not matches("新版") and len(matches("保留")) == 1
    assert conn.execute("SELECT id FROM files").fetchone()[0] == other
    assert conn.execute("SELECT count(*) FROM chunks").fetchone()[0] == 1


def test_fts_failure_rolls_back_chunk(conn):
    with pytest.raises(sqlite3.OperationalError):
        with db.transaction(conn):
            file_id = register(conn, "one")
            conn.execute("DROP TABLE chunks_fts")
            db.insert_chunk(conn, file_id, 0, "test")
    assert conn.execute("SELECT count(*) FROM chunks").fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM chunks_fts").fetchone()[0] == 0


def test_bind_knowledge_multi_chapter_corpus_faq_vs_inbox_faq(conn):
    with db.transaction(conn):
        f_corpus = conn.execute(
            """INSERT INTO files(rel_path, abs_path, file_type, doc_type, sha256, mtime, updated_at)
               VALUES ('corpus://raw/docx/27_demo_faq.md', 'a', 'md', 'faq', 'sha1', 0, 'now')"""
        ).lastrowid
        db.insert_chunk(conn, f_corpus, 0, "c1", title_path="上传类", defer_binding=True)
        db.insert_chunk(conn, f_corpus, 1, "c2", title_path="下载类", defer_binding=True)
        db.bind_knowledge(conn, f_corpus)

        f_inbox = conn.execute(
            """INSERT INTO files(rel_path, abs_path, file_type, doc_type, sha256, mtime, updated_at)
               VALUES ('inbox://faqs/single.md', 'b', 'md', 'faq', 'sha2', 0, 'now')"""
        ).lastrowid
        db.insert_chunk(conn, f_inbox, 0, "s1", title_path="问题", defer_binding=True)
        db.insert_chunk(conn, f_inbox, 1, "s2", title_path="解答", defer_binding=True)
        db.bind_knowledge(conn, f_inbox)

    corpus_keys = {r[0] for r in conn.execute("SELECT knowledge_key FROM chunks WHERE file_id=?", (f_corpus,))}
    inbox_keys = {r[0] for r in conn.execute("SELECT knowledge_key FROM chunks WHERE file_id=?", (f_inbox,))}
    assert corpus_keys == {"corpus://raw/docx/27_demo_faq.md#上传类", "corpus://raw/docx/27_demo_faq.md#下载类"}
    assert inbox_keys == {"inbox://faqs/single.md"}
