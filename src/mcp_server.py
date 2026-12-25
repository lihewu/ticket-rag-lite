from functools import partial, wraps
import json
from pathlib import Path
import re
import sys
from threading import Timer

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if __package__ in (None, ""):
    sys.path.insert(0, str(PROJECT_ROOT))

import anyio
from mcp.server import MCPServer
from mcp.types import CallToolResult, TextContent

from src import feedback, drafts
from src.config import settings
from src.retriever import get_retriever, search_kb as search, warmup_retriever

server = MCPServer("Yaxinwork_KB")

_RESULT_FIELDS = (
    "content", "title_path", "source", "location", "rel_path", "chunk_id",
    "product", "version", "doc_type", "component", "score", "images",
)
_IMG_MD = re.compile(r"!\[([^\]]*)\]\(([^)\n]*)\)")
_DEFAULT_IMG_ALT_LIMIT = 120
_DEFAULT_SEARCH_MAX_CHARS = 8000
_DEFAULT_SECTION_MAX_CHARS = 7500


def _compact_images(text: str, *, include_images: bool = False,
                    alt_limit: int = _DEFAULT_IMG_ALT_LIMIT) -> str:
    """默认折叠超过阈值的冗长 VLM 截图描述，保留开头核心摘要与链接；需要原文时传 include_images=True。"""
    if include_images or not text or "![" not in text:
        return text

    def _shrink(match: re.Match[str]) -> str:
        alt, target = match.group(1), match.group(2)
        if len(alt) <= alt_limit:
            return match.group(0)
        head = alt[:alt_limit].rstrip()
        return f"![{head}…(图片描述已折叠)]({target})"

    return _IMG_MD.sub(_shrink, text)


def _clip_text(text: str, budget: int, suffix: str) -> str:
    if budget <= 0:
        return ""
    if len(text) <= budget:
        return text
    keep = max(0, budget - len(suffix))
    return text[:keep].rstrip() + suffix


def _apply_search_budget(results: list[dict], max_chars: int) -> None:
    """保证 search_kb 默认返回不超过安全字符预算，防止触发宿主落盘。"""
    if max_chars <= 0 or not results:
        return
    # 先估算固定开销，仅在总正文超预算时平滑裁剪尾部低排名条目的正文。
    total = sum(len(row.get("content") or "") for row in results)
    if total <= max_chars:
        return
    suffix = "…(已截断，需全文请调 get_document_section)"
    per_item_floor = max(200, max_chars // max(1, len(results)))
    remaining = max_chars
    for idx, row in enumerate(results):
        content = row.get("content") or ""
        rest_count = len(results) - idx - 1
        allow = max(per_item_floor, remaining - rest_count * per_item_floor)
        if len(content) > allow:
            row["content"] = _clip_text(content, allow, suffix)
        remaining = max(0, remaining - len(row["content"]))


def _json_tool(fn):
    """绕过 SDK 的缩进输出；MCP 协议侧异步丢给工作线程防止 stdio 队头阻塞，直接调用仍保持同步。"""
    @wraps(fn)
    async def call(*args, **kwargs):
        value = await anyio.to_thread.run_sync(partial(fn, *args, **kwargs))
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
              scenario: dict[str, str] | None = None, verbose: bool = False,
              include_images: bool = False, max_chars: int = _DEFAULT_SEARCH_MAX_CHARS) -> dict:
    """检索知识库。默认返回精简正文、出处与评分并折叠冗长截图描述防落盘；verbose=true 返回全量明细。"""
    filters = dict(doc_type=doc_type, product=product, version=version, component=component)
    response = search(query, top_k, mode, filters, scenario=scenario)
    if verbose:
        return response
    projected = []
    for row in response["results"]:
        item = {key: row[key] for key in _RESULT_FIELDS}
        item["content"] = _compact_images(item["content"], include_images=include_images)
        projected.append(item)
    _apply_search_budget(projected, max_chars)
    return {
        "hit_status": response["hit_status"],
        "confidence": response["confidence"],
        "mode_used": response["mode_used"],
        "degraded": response["degraded"],
        "results": projected,
    }


@_json_tool
def get_document_section(rel_path: str, chunk_id: int, window: int = 1,
                         include_images: bool = False,
                         max_chars: int = _DEFAULT_SECTION_MAX_CHARS) -> dict:
    """查看同一文档中命中片段附近的内容。默认 window=1 并去重文档级字段、折叠冗长截图描述防落盘。"""
    rows = get_retriever().section(rel_path, chunk_id, window)
    if not rows:
        return {"rel_path": rel_path, "anchor_chunk_id": chunk_id, "chunks": []}
    first = rows[0]
    chunks = []
    for row in rows:
        entry = {
            "chunk_id": row["chunk_id"],
            "title_path": row["title_path"],
            "location": row["location"],
            "content": _compact_images(row["content"], include_images=include_images),
        }
        if row["images"]:
            entry["images"] = row["images"]
        chunks.append(entry)
    if max_chars > 0:
        total = sum(len(c["content"]) for c in chunks)
        if total > max_chars:
            suffix = "…(边缘片段已截断)"
            # 优先保留锚点片段完整，再按距离锚点由近及远分配剩余预算。
            anchor_idx = next((i for i, c in enumerate(chunks) if c["chunk_id"] == chunk_id), len(chunks) // 2)
            order = sorted(range(len(chunks)), key=lambda i: (abs(i - anchor_idx), i))
            remaining = max_chars
            for pos, i in enumerate(order):
                text = chunks[i]["content"]
                left = len(order) - pos - 1
                floor = 160 if i != anchor_idx else min(len(text), max_chars)
                allow = max(floor, remaining - left * 160) if i != anchor_idx else min(len(text), remaining)
                if len(text) > allow:
                    chunks[i]["content"] = _clip_text(text, allow, suffix)
                remaining = max(0, remaining - len(chunks[i]["content"]))
    return {
        "rel_path": first["rel_path"],
        "source": first["source"],
        "doc_type": first["doc_type"],
        "product": first["product"],
        "version": first["version"],
        "component": first["component"],
        "anchor_chunk_id": chunk_id,
        "chunks": chunks,
    }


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


def _start_background_warmup() -> None:
    timer = Timer(0.2, warmup_retriever)
    timer.name = "kb-warmup"
    timer.daemon = True
    timer.start()


if __name__ == "__main__":
    _start_background_warmup()
    server.run(transport="stdio")
