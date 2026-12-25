"""OpenAI 兼容向量接口。只发送脱敏文本，缓存按模型隔离。"""
import atexit
from collections import OrderedDict
import hashlib
import sqlite3
from threading import Lock
import time

import httpx
import numpy as np

from src import db
from src.config import settings
from src.sanitizer import embedding_text, sanitize_query

_QUERY_CACHE_MAX = 256


class EmbeddingUnavailable(RuntimeError):
    """查询时降级，入库时保留已提交的批次。"""


def unpack(row):
    vector = np.frombuffer(row["vector_blob"], dtype=np.float32)
    if len(vector) != row["dim"] or not np.isfinite(vector).all():
        raise ValueError("向量缓存损坏，请重算")
    return vector


class Embedder:
    def __init__(self, config=settings, transport=None):
        self.config = config
        self.model = config.embedding_model
        self.transport = transport
        self._client = None
        self._client_lock = Lock()
        self._mem_cache: OrderedDict[tuple[str, str], np.ndarray] = OrderedDict()
        self._cache_lock = Lock()
        atexit.register(self.close)

    def _get_client(self) -> httpx.Client:
        client = self._client
        if client is not None and not client.is_closed:
            return client
        with self._client_lock:
            if self._client is None or self._client.is_closed:
                self._client = httpx.Client(
                    timeout=self.config.embedding_timeout_seconds,
                    transport=self.transport,
                    follow_redirects=False,
                )
            return self._client

    def close(self) -> None:
        with self._client_lock:
            if self._client is not None and not self._client.is_closed:
                try:
                    self._client.close()
                except Exception:
                    pass
                self._client = None

    def request(self, texts, *, retry=False):
        if not self.config.embedding_api_key:
            raise EmbeddingUnavailable("本地尚未配置 EMBEDDING_API_KEY")
        if not 1 <= len(texts) <= self.config.embedding_batch_size:
            raise ValueError("向量批次大小无效")
        url = self.config.embedding_base_url + "/embeddings"
        payload = {"model": self.model, "input": [embedding_text(t) for t in texts]}
        headers = {"Authorization": "Bearer " + self.config.embedding_api_key}
        client = self._get_client()
        for attempt in range(3 if retry else 1):
            try:
                response = client.post(url, json=payload, headers=headers)
                response.raise_for_status()
                data = sorted(response.json()["data"], key=lambda row: row["index"])
                if [r["index"] for r in data] != list(range(len(texts))):
                    raise ValueError
                matrix = np.asarray([r["embedding"] for r in data], dtype=np.float32)
                if matrix.ndim != 2 or not matrix.shape[1] or not np.isfinite(matrix).all():
                    raise ValueError
                norms = np.linalg.norm(matrix, axis=1, keepdims=True)
                if np.any(norms == 0) or not np.isfinite(norms).all():
                    raise ValueError
                return matrix / norms
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code not in (408, 429) and exc.response.status_code < 500:
                    raise EmbeddingUnavailable(f"向量服务 HTTP {exc.response.status_code}") from None
            except httpx.RequestError:
                pass
            except (TypeError, ValueError, KeyError, IndexError, OverflowError):
                raise EmbeddingUnavailable("向量响应格式无效") from None
            if retry and attempt < 2:
                time.sleep(0.5 * 2 ** attempt)
        raise EmbeddingUnavailable("向量服务超时或暂不可用")

    def query(self, conn, text):
        safe = sanitize_query(text)
        key = hashlib.sha256(safe.encode()).hexdigest()
        cache_key = (self.model, key)
        with self._cache_lock:
            cached = self._mem_cache.get(cache_key)
            if cached is not None:
                self._mem_cache.move_to_end(cache_key)
                return cached
        row = conn.execute(
            "SELECT * FROM query_embeddings WHERE query_hash=? AND embedding_model=?",
            (key, self.model)).fetchone()
        if row:
            vec = unpack(row)
            self._remember(cache_key, vec)
            return vec
        vec = self.request([safe])[0]
        dim = conn.execute("SELECT value FROM meta WHERE key='embedding_dim'").fetchone()
        if dim and len(vec) != int(dim[0]):
            raise EmbeddingUnavailable("查询向量维度不匹配")
        try:
            with db.transaction(conn):
                conn.execute("INSERT OR REPLACE INTO query_embeddings VALUES(?,?,?,?,CURRENT_TIMESTAMP)",
                             (key, self.model, len(vec), vec.tobytes()))
        except sqlite3.OperationalError:
            # 并发写入或只读连接下容忍缓存写失败，不影响本次检索返回。
            pass
        self._remember(cache_key, vec)
        return vec

    def _remember(self, cache_key: tuple[str, str], vec: np.ndarray) -> None:
        with self._cache_lock:
            self._mem_cache[cache_key] = vec
            self._mem_cache.move_to_end(cache_key)
            while len(self._mem_cache) > _QUERY_CACHE_MAX:
                self._mem_cache.popitem(last=False)

    def pending(self, conn):
        return conn.execute(
            """SELECT DISTINCT c.content_hash, c.content FROM chunks c
               JOIN files f ON f.id=c.file_id AND f.status='active'
               LEFT JOIN chunk_embeddings e ON c.content_hash=e.content_hash AND e.embedding_model=?
               WHERE e.content_hash IS NULL ORDER BY c.content_hash""", (self.model,)).fetchall()

    def populate(self, conn, *, expected_hashes=None):
        """只补缺失哈希，完成全部批次后切换模型标记。"""
        rows = self.pending(conn)
        if expected_hashes is not None and [r["content_hash"] for r in rows] != expected_hashes:
            raise ValueError("待处理内容已变化")
        size = self.config.embedding_batch_size
        dims = {r[0] for r in conn.execute(
            "SELECT DISTINCT dim FROM chunk_embeddings WHERE embedding_model=?", (self.model,))}
        for start in range(0, len(rows), size):
            batch = rows[start:start + size]
            vectors = self.request([r["content"] for r in batch], retry=True)
            dims.add(vectors.shape[1])
            if len(dims) != 1:
                raise ValueError("模型维度发生变化，禁止混用向量")
            with db.transaction(conn):
                conn.executemany(
                    "INSERT OR IGNORE INTO chunk_embeddings VALUES(?,?,?,?,CURRENT_TIMESTAMP)",
                    [(r["content_hash"], self.model, len(v), v.tobytes())
                     for r, v in zip(batch, vectors, strict=True)])
        if len(dims) == 1:
            with db.transaction(conn):
                conn.executemany("INSERT OR REPLACE INTO meta VALUES (?,?)",
                                 [("embedding_model", self.model), ("embedding_dim", str(dims.pop()))])
        return len(rows)
