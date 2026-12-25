from contextlib import closing
import hashlib
import json

import numpy as np
import pytest

from src import db
from src.config import settings
from src.embedder import Embedder
from src.ingest import ingest
from src.retriever import Retriever


class ProbeEmbedder(Embedder):
    def __init__(self, vector):
        super().__init__(settings)
        self.vector = np.asarray(vector, dtype=np.float32)

    def query(self, conn, text):
        return self.vector


def add_file(conn, rel_path, doc_type, contents, product="AISIAM", title="章节"):
    conn.execute(
        """INSERT INTO files(rel_path,abs_path,file_type,doc_type,product,sha256,mtime,updated_at)
           VALUES (?,?,?,?,?,'demo',0,'today')""",
        (rel_path, rel_path, "md", doc_type, product))
    fid = conn.execute("SELECT id FROM files WHERE rel_path=?", (rel_path,)).fetchone()[0]
    for index, text in enumerate(contents):
        db.insert_chunk(conn, fid, index, text, title_path=title, location=f"L{index + 1}")
    return fid


def add_exclusion(conn, rel_path, chunk_id, active=1):
    row = conn.execute("SELECT * FROM chunks WHERE id=?", (chunk_id,)).fetchone()
    conn.execute(
        """INSERT INTO chunk_exclusions
           (rel_path,product,version,knowledge_key,content_revision,content_hash,title_path,location,
            normalized_content,reason,approved_by,active)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
        (rel_path, row["product"], row["version"], row["knowledge_key"], row["content_revision"],
         row["content_hash"], row["title_path"], row["location"],
         db.normalize_for_exclusion(row["content"]), "test", "test", active))


def test_chunk_exclusion_filters_all_paths_and_preserves_rows():
    with closing(db.connect(":memory:")) as conn:
        db.init_db(conn)
        with db.transaction(conn):
            rel = "inbox://manuals/demo.md"
            fid = add_file(conn, rel, "manual",
                           ["alpha target", "beta keep", "gamma keep", "delta keep"], title="同一章节")
            rows = conn.execute("SELECT id FROM chunks WHERE file_id=? ORDER BY id", (fid,)).fetchall()
            assert len({r["id"] for r in rows}) == 4
            target_id = rows[1]["id"]
            add_exclusion(conn, rel, target_id)
            db.bump(conn, "index_version")
        engine = Retriever(conn)
        found = [r["chunk_id"] for r in engine.search("alpha OR beta OR gamma OR delta", 10, "bm25")["results"]]
        assert target_id not in found and len(found) == 3
        assert len(engine.sources()) == 1 and engine.sources()[0]["chunks"] == 3
        assert engine.section(rel, target_id, 2) == []
        visible_neighbors = [r["chunk_id"] for r in engine.section(rel, rows[0]["id"], 2)]
        assert target_id not in visible_neighbors and rows[0]["id"] in visible_neighbors
        assert rows[2]["id"] in visible_neighbors
        # rows/FTS stay in the raw tables (reversible, not physically deleted)
        assert conn.execute("SELECT count(*) FROM chunks WHERE id=?", (target_id,)).fetchone()[0] == 1
        assert conn.execute("SELECT count(*) FROM chunks_fts WHERE rowid=?", (target_id,)).fetchone()[0] == 1


def test_chunk_exclusion_vector_matrix_and_hybrid_hide_target():
    with closing(db.connect(":memory:")) as conn:
        db.init_db(conn)
        model = settings.embedding_model
        with db.transaction(conn):
            rel = "inbox://manuals/demo.md"
            fid = add_file(conn, rel, "manual", ["alpha target", "alpha keep", "other keep"])
            rows = conn.execute("SELECT * FROM chunks WHERE file_id=? ORDER BY id", (fid,)).fetchall()
            target, keep, other = rows
            add_exclusion(conn, rel, target["id"])
            conn.execute("INSERT OR REPLACE INTO meta VALUES('embedding_model',?)", (model,))
            conn.execute("INSERT OR REPLACE INTO meta VALUES('embedding_dim','2')")
            for row, vec in ((target, [1, 0]), (keep, [1, 0]), (other, [0, 1])):
                blob = np.asarray(vec, dtype=np.float32).tobytes()
                conn.execute("INSERT INTO chunk_embeddings VALUES(?,?,?,?,CURRENT_TIMESTAMP)",
                             (row["content_hash"], model, 2, blob))
            db.bump(conn, "index_version")
        engine = Retriever(conn, ProbeEmbedder([1, 0]))
        engine._load()
        assert target["id"] not in engine._vectors and keep["id"] in engine._vectors
        for mode in ("vector", "hybrid"):
            response = engine.search("alpha", 10, mode)
            ids = [r["chunk_id"] for r in response["results"]]
            assert target["id"] not in ids and keep["id"] in ids
            assert response["confidence"] == pytest.approx(1.0)
        # restore by deactivating the rule -> visible again
        with db.transaction(conn):
            conn.execute("UPDATE chunk_exclusions SET active=0")
            db.bump(conn, "index_version")
        restored = Retriever(conn, ProbeEmbedder([1, 0]))
        assert target["id"] in [r["chunk_id"] for r in restored.search("alpha", 10, "vector")["results"]]
        assert restored.sources()[0]["chunks"] == 3


def test_ingest_blocks_rechunk_that_still_contains_excluded_text(tmp_path):
    corpus, inbox = tmp_path / "corpus", tmp_path / "inbox"
    corpus.mkdir()
    inbox.mkdir()
    path = corpus / "manual.md"
    original = "# 章节\nalpha 旧高风险操作步骤，必须保持隔离。" + "说明" * 20
    path.write_text(original, encoding="utf-8")
    db_path = tmp_path / "kb.sqlite"
    with closing(db.connect(db_path)) as conn:
        db.init_db(conn)
        assert ingest(conn, corpus, inbox, logs=tmp_path / "logs")["added"] == 1
        row = conn.execute("SELECT c.*, f.rel_path FROM chunks c JOIN files f ON f.id=c.file_id").fetchone()
        rel = row["rel_path"]
        with db.transaction(conn):
            add_exclusion(conn, rel, row["id"])
            db.bump(conn, "index_version")
        # unchanged sync keeps the rule and target hidden
        stats = ingest(conn, corpus, inbox, logs=tmp_path / "logs")
        assert stats["updated"] == 0 and stats["removed"] == 0
        assert Retriever(conn).search("alpha", 10, "bm25")["results"] == []
        # same content re-chunked (new chunk ids) still matches by rel_path + content_hash
        with db.transaction(conn):
            fid = conn.execute("SELECT id FROM files WHERE rel_path=?", (rel,)).fetchone()[0]
            db.delete_chunks(conn, fid)
            new_id = db.insert_chunk(conn, fid, 0, row["content"], title_path=row["title_path"])
            db.verify_exclusions_after_write(conn, fid, rel)
            db.bump(conn, "index_version")
        assert new_id != row["id"]
        assert Retriever(conn).search("alpha", 10, "bm25")["results"] == []
        # re-slice preserving risky text under a changed hash is blocked and rolled back
        path.write_text(original + "\n追加内容", encoding="utf-8")
        with pytest.raises(db.ExclusionConflictError):
            ingest(conn, corpus, inbox, logs=tmp_path / "logs")
        assert conn.execute("SELECT count(*) FROM chunks WHERE id=?", (new_id,)).fetchone()[0] == 1
        # risky text removed completely -> sync allowed; dormant rule no longer blocks new content
        path.write_text("# 章节\n完全不同的普通内容，不含旧步骤。" + "示例" * 20, encoding="utf-8")
        assert ingest(conn, corpus, inbox, logs=tmp_path / "logs")["modified"] == 1
        assert Retriever(conn).search("普通内容", 10, "bm25")["results"]
