"""本地 FTS5 和向量检索。一个检索实例固定使用同一线程和 SQLite 连接。"""
import json
from pathlib import Path, PurePosixPath
from threading import Lock, local

import numpy as np

from src import authority, db, feedback
from src.config import DB_PATH, settings
from src.embedder import Embedder, EmbeddingUnavailable, unpack
from src.sanitizer import sanitize_query, scrub_helpdesk
from src.segmenter import safe_match_expr, tokenize

_FIELDS = ("doc_type", "product", "version", "component")
_SHARED_VECTORS_LOCK = Lock()
_SHARED_VECTORS: dict[str, tuple[tuple, np.ndarray, np.ndarray, dict[int, int]]] = {}
_SHARED_EMBEDDER_LOCK = Lock()
_SHARED_EMBEDDER: Embedder | None = None


def _default_embedder() -> Embedder:
    global _SHARED_EMBEDDER
    if _SHARED_EMBEDDER is None:
        with _SHARED_EMBEDDER_LOCK:
            if _SHARED_EMBEDDER is None:
                _SHARED_EMBEDDER = Embedder()
    return _SHARED_EMBEDDER


def _db_file_key(conn) -> str:
    try:
        for row in conn.execute("PRAGMA database_list"):
            if row["name"] == "main":
                raw = row["file"] or ""
                return str(Path(raw).resolve()) if raw else ""
    except Exception:
        pass
    return ""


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


_NOT_EXCLUDED = """NOT EXISTS (SELECT 1 FROM chunk_exclusions x
                    WHERE x.active=1 AND x.rel_path=f.rel_path AND x.content_hash=c.content_hash)"""


def _where(filters):
    conditions = ["f.status='active'", _NOT_EXCLUDED]
    params = []
    for key, value in (filters or {}).items():
        if key not in _FIELDS:
            raise ValueError("不支持的检索过滤字段")
        if value is None:
            continue
        items = value if isinstance(value, list) else [value]
        if not all(isinstance(v, str) for v in items):
            raise ValueError("过滤条件应为字符串或字符串列表")
        if not items:
            conditions.append("0")
        elif key == "component":
            conditions.append(f"lower(c.component) IN ({','.join('?' for _ in items)})")
            params.extend(v.lower() for v in items)
        else:
            conditions.append(f"c.{key} IN ({','.join('?' for _ in items)})")
            params.extend(items)
    return " AND ".join(conditions), params


def _result(row):
    item = {key: row[key] for key in (*_FIELDS, "content", "title_path", "location", "rel_path")}
    for key in ("knowledge_key", "content_revision"):
        item[key] = row[key] if key in row.keys() else ""
    # 兼容修补前的本地索引及旧快照，覆盖检索结果和相邻章节两个出口。
    if item["rel_path"].startswith("inbox://faqs/helpdesk/"):
        for key in ("title_path", "content"):
            item[key] = scrub_helpdesk(item[key])
    item.update(chunk_id=row["id"], source=PurePosixPath(row["rel_path"]).name,
                images=json.loads(row["images_json"]))
    return item


class Retriever:
    def __init__(self, conn, embedder=None, *, rerank=None, at=None, authority=None):
        self.conn = conn
        self.embedder = embedder or _default_embedder()
        self.rerank = rerank
        self.at = at
        self.authority = authority
        self._db_key = _db_file_key(conn)
        self._stamp = self._data_version = None
        self._feedback_stamp = None
        self._feedback_cache = {}
        self._vectors = {}
        self._all_ids = np.empty(0, dtype=np.int64)
        self._meta_version = None
        self._meta_arrays = None

    def _load(self):
        # data_version also changes on feedback and query cache writes. Only index changes
        # require decoding vectors. Read meta even on this connection's own writes.
        version = (self.conn.execute("PRAGMA data_version").fetchone()[0], self.conn.total_changes)
        if self._stamp is not None and version == self._data_version:
            return
        meta = dict(self.conn.execute("SELECT key,value FROM meta"))
        stamp = (meta.get("index_version"), meta.get("embedding_model"), meta.get("embedding_dim"))
        if self._stamp == stamp:
            self._data_version = version
            return
        if not meta.get("embedding_model"):
            raise EmbeddingUnavailable("尚未构建向量")
        if meta["embedding_model"] != self.embedder.model:
            raise ValueError("向量模型不一致，请先使用 --embed 重算")
        if self._db_key:
            with _SHARED_VECTORS_LOCK:
                shared = _SHARED_VECTORS.get(self._db_key)
            if shared is not None and shared[0] == stamp:
                _, self._matrix, self._all_ids, self._vectors = shared
                self._stamp, self._data_version = stamp, version
                self._meta_version = None
                return
        rows = self.conn.execute(
            f"""SELECT c.id, e.vector_blob, e.dim FROM chunks c
               JOIN files f ON f.id=c.file_id AND f.status='active'
               LEFT JOIN chunk_embeddings e ON e.content_hash=c.content_hash AND e.embedding_model=?
               WHERE {_NOT_EXCLUDED}
               ORDER BY c.id""", (self.embedder.model,)).fetchall()
        if not rows or any(r["dim"] != int(meta["embedding_dim"]) for r in rows):
            raise EmbeddingUnavailable("向量索引不完整")
        matrix = np.stack([unpack(r) for r in rows])
        matrix.flags.writeable = False
        all_ids = np.array([r["id"] for r in rows], dtype=np.int64)
        all_ids.flags.writeable = False
        vectors = {int(cid): i for i, cid in enumerate(all_ids)}
        if self._db_key:
            with _SHARED_VECTORS_LOCK:
                _SHARED_VECTORS[self._db_key] = (stamp, matrix, all_ids, vectors)
        self._matrix = matrix
        self._all_ids = all_ids
        self._vectors = vectors
        self._stamp, self._data_version = stamp, version
        self._meta_version = None

    def _load_meta(self):
        """按 data_version 缓存活跃片段的轻量过滤列，避免每次检索重复扫描 SQLite 与拷贝全矩阵。"""
        version = (self.conn.execute("PRAGMA data_version").fetchone()[0], self.conn.total_changes)
        if self._meta_arrays is not None and self._meta_version == version:
            return self._meta_arrays
        n = len(self._all_ids)
        active = np.zeros(n, dtype=bool)
        doc_type = np.empty(n, dtype=object)
        product = np.empty(n, dtype=object)
        version_col = np.empty(n, dtype=object)
        component = np.empty(n, dtype=object)
        rows = self.conn.execute(
            f"""SELECT c.id, c.doc_type, c.product, c.version, lower(c.component) AS comp_lower
               FROM chunks c JOIN files f ON f.id=c.file_id
               WHERE f.status='active' AND {_NOT_EXCLUDED}"""
        )
        vectors = self._vectors
        for cid, dt, prod, ver, comp in rows:
            idx = vectors.get(cid)
            if idx is not None:
                active[idx] = True
                doc_type[idx] = dt
                product[idx] = prod
                version_col[idx] = ver
                component[idx] = comp
        self._meta_arrays = {
            "active": active,
            "doc_type": doc_type,
            "product": product,
            "version": version_col,
            "component": component,
        }
        self._meta_version = version
        return self._meta_arrays

    def _vector_mask(self, filters):
        arrays = self._load_meta()
        mask = arrays["active"].copy()
        for key, value in (filters or {}).items():
            if value is None:
                continue
            items = value if isinstance(value, list) else [value]
            if not items:
                mask[:] = False
                break
            targets = [v.lower() for v in items] if key == "component" else items
            if len(targets) == 1:
                mask &= (arrays[key] == targets[0])
            else:
                mask &= np.isin(arrays[key], targets)
        return mask

    def _apply_feedback(self, ranked, filters, scenario):
        config = self.rerank if self.rerank is not None else settings.retrieval["feedback_rerank"]
        stamp = (self.conn.execute("SELECT value FROM meta WHERE key='feedback_version'").fetchone()[0],
                 feedback.pack(config))
        if stamp != self._feedback_stamp:
            self._feedback_cache.clear()
            self._feedback_stamp = stamp
        if not ranked:
            return
        ids = [r["chunk_id"] for r in ranked]
        keys = {r[0]: tuple(r)[1:] for r in self.conn.execute(
            """SELECT id,knowledge_key,content_revision,product FROM chunks
               WHERE id IN (SELECT value FROM json_each(?))""", (json.dumps(ids),))}

        def single(field):
            value = (scenario or {}).get(field, (filters or {}).get(field))
            if isinstance(value, list):
                return value[0] if len(value) == 1 else None
            return value

        # Document metadata (especially 'all') is not evidence of a ticket's version.
        version = single("version") or "unknown"
        component = "".join((single("component") or "").lower().split())
        for item in ranked:
            ref = keys.get(item["chunk_id"])
            if ref is None:
                continue
            scope = (*ref, version, component)
            if config["enabled"] or scope not in self._feedback_cache:
                self._feedback_cache[scope] = feedback.measures(self.conn, scope, config, self.at)
            info = self._feedback_cache[scope]
            item.update(base_rrf_score=item["score"], feedback_factor=info["feedback_factor"],
                        override_status=info["override_status"])
            item["score"] *= info["feedback_factor"]

    def _apply_authority(self, ranked, safe, filters, scenario):
        """来源权威性×版本×问题类型重排；关闭时保持原排名、原分数原样返回。"""
        config = self.authority if self.authority is not None else settings.retrieval.get("authority_rerank")
        if not ranked or not config or not config.get("enabled"):
            return False
        query_info = authority.analyze_query(safe, filters, scenario)
        top_base = max(r.get("base_rrf_score", r["score"]) for r in ranked)
        ids = [r["chunk_id"] for r in ranked]
        rows = {r["id"]: r for r in self.conn.execute(
            """SELECT c.*, f.rel_path FROM chunks c JOIN files f ON f.id=c.file_id
               WHERE c.id IN (SELECT value FROM json_each(?))""", (json.dumps(ids),))}
        pre_sorted = sorted(ranked, key=lambda r: (-r["score"], r["chunk_id"]))
        for rank, item in enumerate(pre_sorted, 1):
            item["original_rank"] = rank
        for item in ranked:
            row = rows.get(item["chunk_id"])
            if row is None:
                continue
            item.setdefault("base_rrf_score", item["score"])
            item.setdefault("feedback_factor", 1.0)
            data = dict(row)
            data["base_rrf_score"] = item["base_rrf_score"]
            profile = authority.evaluate(data, query_info, config, top_base)
            item["authority_factor"] = profile["authority_factor"]
            item["score"] = item["base_rrf_score"] * item["feedback_factor"] * profile["authority_factor"]
            profile.update(
                base_rrf_score=round(item["base_rrf_score"], 6),
                feedback_factor=item["feedback_factor"],
                score_before_authority=round(item["base_rrf_score"] * item["feedback_factor"], 6),
                final_score=round(item["score"], 6),
                original_rank=item["original_rank"],
            )
            item["authority_rerank"] = profile
        ranked.sort(key=lambda r: (-r["score"], r["chunk_id"]))
        for rank, item in enumerate(ranked, 1):
            if "authority_rerank" in item:
                item["authority_rerank"]["final_rank"] = rank
        return True

    def _apply_applicability(self, results, query_info):
        """版本适用性/可引用性判断：独立于 authority_rerank 开关，始终随结果输出。"""
        source_rules = self.authority.get("source_rules") if isinstance(self.authority, dict) else None
        for item in results:
            app = authority.evaluate_applicability(item, query_info, source_rules=source_rules)
            if item.get("override_status") == "version_scoped" and not app["direct_citation_allowed"]:
                app["underlying_relation"] = app["relation"]
                app.update(relation="version_scoped_override", direct_citation_allowed=True,
                           reference_only=False, block_action="allow",
                           reason="人工复核版本白名单已显式覆盖当前版本")
            item["applicability"] = app
        if query_info.get("version_conflict"):
            summary = {
                "requested_versions": query_info["versions"],
                "multi_version": query_info["multi_version"],
                "version_conflict": True,
                "conflict_reason": query_info["conflict_reason"],
                "top_relation": "filter_conflict",
                "direct_citation_allowed": False,
                "block_action": "clarify",
                "reason": query_info["conflict_reason"],
                "top_evidence_versions": results[0]["applicability"]["evidence_versions"] if results else [],
                "top_evidence_source": results[0]["applicability"]["version_evidence_source"] if results else "",
            }
            return summary
        top = results[0] if results else None
        if top is None:
            return {
                "requested_versions": query_info["versions"],
                "multi_version": query_info["multi_version"],
                "version_conflict": False,
                "conflict_reason": "",
                "top_relation": "no_results",
                "direct_citation_allowed": False,
                "block_action": "clarify",
                "reason": "没有可评估适用版本的候选结果",
                "top_evidence_versions": [],
                "top_evidence_source": "",
            }
        app = top["applicability"]
        return {
            "requested_versions": query_info["versions"],
            "multi_version": query_info["multi_version"],
            "version_conflict": False,
            "conflict_reason": "",
            "top_relation": app["relation"],
            "direct_citation_allowed": app["direct_citation_allowed"],
            "block_action": app["block_action"],
            "reason": app["reason"],
            "top_evidence_versions": app["evidence_versions"],
            "top_evidence_source": app["version_evidence_source"],
        }

    def search(self, query, top_k=5, mode="hybrid", filters=None, *, scenario=None):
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
                mask = self._vector_mask(filters)
                if mask.any():
                    vec = self.embedder.query(self.conn, safe)
                    if len(vec) != self._matrix.shape[1]:
                        raise EmbeddingUnavailable("向量维度不符")
                    matched_count = int(mask.sum())
                    if matched_count == len(self._all_ids):
                        scores = self._matrix @ vec
                        top_rows = np.argsort(-scores, kind="stable")[:limit]
                        vector = {int(self._all_ids[i]): (rank, float(np.clip(scores[i], 0, 1)))
                                  for rank, i in enumerate(top_rows, 1)}
                    elif matched_count * 6 < len(self._all_ids):
                        sub_idx = np.flatnonzero(mask)
                        scores = self._matrix[sub_idx] @ vec
                        top_local = np.argsort(-scores, kind="stable")[:limit]
                        vector = {int(self._all_ids[sub_idx[i]]): (rank, float(np.clip(scores[i], 0, 1)))
                                  for rank, i in enumerate(top_local, 1)}
                    else:
                        scores = self._matrix @ vec
                        masked_scores = np.where(mask, scores, -np.inf)
                        take = min(limit, matched_count)
                        top_rows = np.argsort(-masked_scores, kind="stable")[:take]
                        vector = {int(self._all_ids[i]): (rank, float(np.clip(scores[i], 0, 1)))
                                  for rank, i in enumerate(top_rows, 1)}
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
        self._apply_feedback(ranked, filters, scenario)
        self._apply_authority(ranked, safe, filters, scenario)
        ranked.sort(key=lambda r: (-r["score"], r["chunk_id"]))
        results = []
        for result in ranked[:top_k]:
            row = self.conn.execute(
                """SELECT c.*, f.rel_path FROM chunks c JOIN files f ON c.file_id=f.id
                   WHERE c.id=? AND f.status='active'""", (result["chunk_id"],)).fetchone()
            if row:
                results.append({**_result(row), **result})
        confidence = max((sim for _, sim in vector.values()), default=None)
        query_info = authority.analyze_query(safe, filters, scenario)
        applicability_summary = self._apply_applicability(results, query_info)
        return dict(hit_status=status(confidence, bool(results)), confidence=confidence,
                    mode_used=used, degraded=mode != used, results=results,
                    applicability_summary=applicability_summary)

    def sources(self, doc_type=None, version=None, *, keyword=None, limit=None, offset=0):
        where, args = _where({"doc_type": doc_type, "version": version})
        if keyword:
            where += " AND instr(lower(f.rel_path), lower(?)) > 0"
            args.append(keyword)
        # SQLite 的 LIMIT -1 保留内部调用和 HTTP 接口默认的完整列表。
        args.extend((-1 if limit is None else limit, offset))
        return [dict(r) for r in self.conn.execute(
            f"""SELECT f.rel_path, f.doc_type, f.product, f.version, f.component, count(*) AS chunks
                FROM files f JOIN chunks c ON c.file_id=f.id WHERE {where}
                GROUP BY f.id ORDER BY f.rel_path LIMIT ? OFFSET ?""", args)]

    def section(self, rel_path, chunk_id, window=2):
        if window < 0:
            raise ValueError("window 不可为负")
        return [_result(r) for r in self.conn.execute(
            f"""SELECT c.*, f.rel_path FROM chunks anchor JOIN files f ON anchor.file_id=f.id
               JOIN chunks c ON c.file_id=f.id
               WHERE anchor.id=? AND f.rel_path=? AND f.status='active'
                 AND NOT EXISTS (SELECT 1 FROM chunk_exclusions x
                                 WHERE x.active=1 AND x.rel_path=f.rel_path
                                   AND x.content_hash=anchor.content_hash)
                 AND NOT EXISTS (SELECT 1 FROM chunk_exclusions x
                                 WHERE x.active=1 AND x.rel_path=f.rel_path
                                   AND x.content_hash=c.content_hash)
                 AND abs(c.chunk_index-anchor.chunk_index)<=? ORDER BY c.chunk_index""",
            (chunk_id, rel_path, window))]


_threads = local()


def get_retriever():
    if not hasattr(_threads, "engine"):
        if not DB_PATH.exists():
            raise FileNotFoundError("请先运行 python -m src.ingest")
        conn = db.connect()
        try:
            db.init_db(conn)
            _threads.engine = Retriever(conn)
        except BaseException:
            conn.close()
            raise
    return _threads.engine


def search_kb(query: str, top_k: int = 5, mode: str = "hybrid", filters: dict | None = None, *,
              scenario: dict | None = None) -> dict:
    return get_retriever().search(query, top_k, mode, filters, scenario=scenario)


def warmup_retriever() -> None:
    """进程启动后后台预热共享向量矩阵、元数据缓存与 jieba 词典，失败不影响服务启动。"""
    try:
        tokenize("预热")
    except Exception:
        pass
    try:
        engine = get_retriever()
        engine._load()
        engine._load_meta()
    except Exception:
        pass
