from pathlib import Path
import sys

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if __package__ in (None, ""):
    sys.path.insert(0, str(PROJECT_ROOT))

from mcp.server import MCPServer

from src.retriever import get_retriever, search_kb as search

server = MCPServer("Yaxinwork_KB")


@server.tool()
def search_kb(query: str, top_k: int = 5, doc_type: str | None = None,
              product: str | None = None, version: str | None = None,
              mode: str = "hybrid") -> dict:
    """检索知识库并返回置信度、出处和图片引用。"""
    return search(query, top_k, mode, dict(doc_type=doc_type, product=product, version=version))


@server.tool()
def get_document_section(rel_path: str, chunk_id: int, window: int = 2) -> list[dict]:
    """查看同一文档中命中片段附近的内容。"""
    return get_retriever().section(rel_path, chunk_id, window)


@server.tool()
def list_sources(doc_type: str | None = None, version: str | None = None) -> list[dict]:
    """列出当前有效文档及片段数。"""
    return get_retriever().sources(doc_type, version)


if __name__ == "__main__":
    server.run(transport="stdio")
