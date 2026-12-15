"""本地 FTS5 和向量检索。一个检索实例固定使用同一线程和 SQLite 连接。"""
import json
from pathlib import PurePosixPath
from threading import local

import numpy as np

from src import db
from src.config import DB_PATH, settings
from src.embedder import Embedder, EmbeddingUnavailable, unpack
from src.sanitizer import sanitize_query, scrub_helpdesk
from src.segmenter import safe_match_expr, tokenize

_FIELDS = ("doc_type", "product", "version", "component")


def rrf(bm25_rank, vector_rank):
    config = settings.retrieval["rrf"]
    return sum(config[key] / (config["k"] + rank)
               for key, rank in (("w_bm25", bm25_rank), ("w_vec", vector_rank)) if rank)


def status(confidence, any_hits):
    thresholds = settings.retrieval["thresholds"]
    if not any_hits:
        return "no_match"
    if confidence is None:
        return "low"
    if confidence >= thresholds["t_high"]:
        return "high"
    return "low" if confidence >= thresholds["t_low"] else "no_match"


def _where(filters):
    conditions = ["f.status='active'"]
    params = []
    for key, value in (filters or {}).items():
        if key not in _FIELDS:
            raise ValueError("不支持的检索过滤字段")
        if value is None:
            continue
        items = value if isinstance(value, list) else [value]
        if not all(isinstance(v, str) for v in items):
            raise ValueError("过滤条件应为字符串或字符串列表")
        conditions.append(f"c.{key} IN ({','.join('?' for _ in items)})" if items else "0")
        params.extend(items)
    return " AND ".join(conditions), params


def _result(row):
    item = {key: row[key] for key in (*_FIELDS, "content", "title_path", "location", "rel_path")}
    # 兼容修补前的本地索引及旧快照，覆盖检索结果和相邻章节两个出口。
    if item["rel_path"].startswith("inbox://faqs/helpdesk/"):
        for key in ("title_path", "content"):
            item[key] = scrub_helpdesk(item[key])
    item.update(chunk_id=row["id"], source=PurePosixPath(row["rel_path"]).name,
                images=json.loads(row["images_json"]))
    return item


class Retriever:
    def __init__(self, conn, embedder=None):
        self.conn = conn
        self.embedder = embedder or Embedder()
        self._stamp = None
        self._vectors = {}

    def _load(self):
        stamp = self.conn.execute("PRAGMA data_version").fetchone()[0]
        if self._stamp == stamp:
            return
        meta = dict(self.conn.execute("SELECT key,value FROM meta"))
        if not meta.get("embedding_model"):
            raise EmbeddingUnavailable("尚未构建向量")
        if meta["embedding_model"] != self.embedder.model:
            raise ValueError("向量模型不一致，请先使用 --embed 重算")
        rows = self.conn.execute(
            """SELECT c.id, e.vector_blob, e.dim FROM chunks c
               JOIN files f ON f.id=c.file_id AND f.status='active'
               LEFT JOIN chunk_embeddings e ON e.content_hash=c.content_hash AND e.embedding_model=?
               ORDER BY c.id""", (self.embedder.model,)).fetchall()
        if not rows or any(r["dim"] != int(meta["embedding_dim"]) for r in rows):
            raise EmbeddingUnavailable("向量索引不完整")
        self._matrix = np.stack([unpack(r) for r in rows])
        self._vectors = {r["id"]: i for i, r in enumerate(rows)}
        self._stamp = stamp

    def search(self, query, top_k=5, mode="hybrid", filters=None):
        if mode not in ("bm25", "hybrid", "vector") or not isinstance(top_k, int) or top_k <= 0:
            raise ValueError("mode 或 top_k 无效")
        safe = sanitize_query(query).strip()
        where, args = _where(filters)
        limit = settings.top_n(top_k)
        vector = {}
        bm25 = {}
        used = mode
        if mode != "bm25" and safe:
            try:
                self._load()
                ids = [r[0] for r in self.conn.execute(
                    f"SELECT c.id FROM chunks c JOIN files f ON f.id=c.file_id WHERE {where} ORDER BY c.id",
                    args)]
                if ids:
                    matrix = self._matrix[[self._vectors[i] for i in ids]]
                    vec = self.embedder.query(self.conn, safe)
                    if len(vec) != matrix.shape[1]:
                        raise EmbeddingUnavailable("向量维度不符")
                    scores = matrix @ vec
                    vector = {ids[i]: (rank, float(np.clip(scores[i], 0, 1)))
                              for rank, i in enumerate(np.argsort(-scores, kind="stable")[:limit], 1)}
            except EmbeddingUnavailable:
                used = "bm25"
        if used != "vector":
            expr = safe_match_expr(tokenize(safe))
            if expr:
                rows = self.conn.execute(
                    f"""SELECT c.id, bm25(chunks_fts) AS score FROM chunks_fts
                        JOIN chunks c ON c.id=chunks_fts.rowid JOIN files f ON f.id=c.file_id
                        WHERE chunks_fts MATCH ? AND {where} ORDER BY score,c.id LIMIT ?""",
                    [expr, *args, limit])
                bm25 = {r[0]: (rank, r[1]) for rank, r in enumerate(rows, 1)}

        ranked = []
        for cid in bm25.keys() | vector.keys():
            br, raw = bm25.get(cid, (None, None))
            vr, sim = vector.get(cid, (None, None))
            ranked.append(dict(chunk_id=cid, bm25_rank=br, vector_rank=vr, vector_sim=sim,
                               bm25_score=raw, score=rrf(br, vr)))
        ranked.sort(key=lambda r: (-r["score"], r["chunk_id"]))
        results = []
        for result in ranked[:top_k]:
            row = self.conn.execute(
                """SELECT c.*, f.rel_path FROM chunks c JOIN files f ON c.file_id=f.id
                   WHERE c.id=? AND f.status='active'""", (result["chunk_id"],)).fetchone()
            if row:
                results.append({**_result(row), **result})
        confidence = max((sim for _, sim in vector.values()), default=None)
        return dict(hit_status=status(confidence, bool(results)), confidence=confidence,
                    mode_used=used, degraded=mode != used, results=results)

    def sources(self, doc_type=None, version=None):
        where, args = _where({"doc_type": doc_type, "version": version})
        return [dict(r) for r in self.conn.execute(
            f"""SELECT f.rel_path, f.doc_type, f.product, f.version, f.component, count(*) AS chunks
                FROM files f JOIN chunks c ON c.file_id=f.id WHERE {where}
                GROUP BY f.id ORDER BY f.rel_path""", args)]

    def section(self, rel_path, chunk_id, window=2):
        if window < 0:
            raise ValueError("window 不可为负")
        return [_result(r) for r in self.conn.execute(
            """SELECT c.*, f.rel_path FROM chunks anchor JOIN files f ON anchor.file_id=f.id
               JOIN chunks c ON c.file_id=f.id
               WHERE anchor.id=? AND f.rel_path=? AND f.status='active'
                 AND abs(c.chunk_index-anchor.chunk_index)<=? ORDER BY c.chunk_index""",
            (chunk_id, rel_path, window))]


_threads = local()


def get_retriever():
    if not hasattr(_threads, "engine"):
        if not DB_PATH.exists():
            raise FileNotFoundError("请先运行 python -m src.ingest")
        _threads.engine = Retriever(db.connect())
    return _threads.engine


def search_kb(query: str, top_k: int = 5, mode: str = "hybrid", filters: dict | None = None) -> dict:
    return get_retriever().search(query, top_k, mode, filters)
