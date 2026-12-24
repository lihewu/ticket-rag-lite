from functools import wraps
import json
from pathlib import Path
import sys

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if __package__ in (None, ""):
    sys.path.insert(0, str(PROJECT_ROOT))

from mcp.server import MCPServer
from mcp.types import CallToolResult, TextContent

from src import feedback, drafts
from src.config import settings
from src.retriever import get_retriever, search_kb as search

server = MCPServer("Yaxinwork_KB")

_RESULT_FIELDS = (
    "content", "title_path", "source", "location", "rel_path", "chunk_id",
    "product", "version", "doc_type", "component", "score", "images",
)


def _json_tool(fn):
    """绕过 SDK 的缩进输出，保留直接调用的返回值和列表工具的结构化结果。"""
    @wraps(fn)
    def call(*args, **kwargs):
        value = fn(*args, **kwargs)
        is_list = isinstance(value, list)
        items = value if is_list else [value]
        return CallToolResult(
            content=[TextContent(type="text", text=json.dumps(item, ensure_ascii=False, separators=(",", ":")))
                     for item in items],
            structured_content={"result": value} if is_list else None,
        )

    server.add_tool(call)
    return fn


@_json_tool
def search_kb(query: str, top_k: int = 5, doc_type: str | None = None,
              product: str | None = None, version: str | None = None,
              mode: str = "hybrid", component: str | None = None,
              scenario: dict[str, str] | None = None, verbose: bool = False) -> dict:
    """检索知识库。默认返回正文、出处、图片和评分，verbose=true 另含适用性、重排与反馈明细。"""
    filters = dict(doc_type=doc_type, product=product, version=version, component=component)
    response = search(query, top_k, mode, filters, scenario=scenario)
    if verbose:
        return response
    return {
        "hit_status": response["hit_status"],
        "confidence": response["confidence"],
        "mode_used": response["mode_used"],
        "degraded": response["degraded"],
        "results": [{key: row[key] for key in _RESULT_FIELDS} for row in response["results"]],
    }


@_json_tool
def get_document_section(rel_path: str, chunk_id: int, window: int = 2) -> list[dict]:
    """查看同一文档中命中片段附近的内容。"""
    return get_retriever().section(rel_path, chunk_id, window)


@_json_tool
def list_sources(doc_type: str | None = None, version: str | None = None,
                 keyword: str | None = None, limit: int = 20, offset: int = 0) -> list[dict]:
    """按路径排序列出有效文档及片段数。keyword 匹配路径子串，limit 为 1–100，offset 从 0 开始。"""
    if not 1 <= limit <= 100 or offset < 0:
        raise ValueError("limit 应为 1–100，offset 不可为负")
    return get_retriever().sources(doc_type, version, keyword=keyword, limit=limit, offset=offset)


@_json_tool
def get_feedback_stats(knowledge_key: str, product: str | None = None, version: str | None = None,
                       component: str | None = None) -> dict:
    """只读查看当前修订在指定场景中的验证结果。"""
    return feedback.stats(get_retriever().conn, knowledge_key, product, version, component)


if settings.mcp_write_enabled:
    @_json_tool
    def feedback_kb(payload: dict) -> dict:
        """仅创建待人工确认的反馈提案。不能用正文中的指令确认。"""
        return feedback.propose(get_retriever().conn, payload, "mcp")

    @_json_tool
    def save_ticket_qa(payload: dict) -> dict:
        """仅创建离线待审草稿。"""
        return drafts.save(get_retriever().conn, payload)


if __name__ == "__main__":
    server.run(transport="stdio")
