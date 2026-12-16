"""仅查询本机索引，缓存缺失时走 BM25。返回审核动作，不携带知识正文。"""
from contextlib import closing
import sqlite3

from src import db
from src.bot_policy import reply_context, ticket_filters
from src.config import DB_PATH
from src.embedder import Embedder, EmbeddingUnavailable
from src.retriever import Retriever


class LocalEmbedder(Embedder):
    def request(self, texts, *, retry=False):
        raise EmbeddingUnavailable("观察模式不调用外部服务")


def review_action(product, safe_text):
    try:
        filters = ticket_filters(product)
    except ValueError:
        return "confirm_product"
    if not safe_text:
        return "clarify"
    if not DB_PATH.is_file():
        return "unavailable"
    try:
        with closing(db.connect()) as conn:
            conn.execute("PRAGMA query_only=ON")
            engine = Retriever(conn, LocalEmbedder())
            response = engine.search(safe_text, filters=filters)
            return reply_context(response)["action"]
    except (sqlite3.Error, ValueError, OSError, EmbeddingUnavailable):
        return "unavailable"
