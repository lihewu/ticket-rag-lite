"""Bot 调用侧的显式范围、版本适用性与引用策略。检索接口和原始评分不变。"""
from src.config import settings

_CLARIFY_MESSAGE = "请补充确认产品及具体版本（含 SP/REP 等补丁信息），或转人工处理。"
_REVIEW_MESSAGE = "命中资料适用的版本与当前询问不一致，不能作为直接结论；仅可作标明范围的人工参考，请补充信息或转人工复核。"


def ticket_filters(product, *, deployment=False):
    """只接收上游确认的产品，不根据提问内容猜测，也不跨产品回退。"""
    if product not in settings.metadata["enums"]["product"]:
        raise ValueError("请先确认工单产品")
    # 网关与中间件手册独立归类。AISIAM 的部署问题也需要这些来源。
    products = [product]
    if product == "AISIAM":
        products.extend(["运维网关", "通用中间件"])
    filters = {"product": products}
    if deployment:
        filters["doc_type"] = ["manual", "config", "script"]
    return filters


def _blocked_decision(top):
    """Applicability is emitted by the retriever regardless of rerank switches.

    Missing block means legacy/offline response shape; keep the original threshold flow.
    """
    app = top.get("applicability") if isinstance(top, dict) else None
    if not isinstance(app, dict):
        return None
    relation = app.get("relation")
    if app.get("direct_citation_allowed") is True:
        return None
    action = app.get("block_action")
    if action not in ("clarify", "review"):
        action = "review" if relation == "incompatible" else "clarify"
    reason = app.get("reason") or (_REVIEW_MESSAGE if action == "review" else _CLARIFY_MESSAGE)
    return {"action": action, "sources": [], "message": reason}


def reply_context(response):
    """仅将允许引用的内容交给生成端。low 和 no_match 不透传候选片段。"""
    if response.get("hit_status") == "no_match":
        return {"action": "clarify", "sources": [],
                "message": "知识库暂无匹配依据。请补充产品版本、组件及脱敏报错，或转人工处理。"}
    results = response.get("results") or []
    top = results[0] if results else None
    app = top.get("applicability") if isinstance(top, dict) else None
    # 用户输入与过滤/场景版本冲突时不静默猜测，直接要求确认，不进入引用判断。
    if isinstance(app, dict) and app.get("relation") == "filter_conflict":
        return {"action": "clarify", "sources": [],
                "message": app.get("reason") or _CLARIFY_MESSAGE}
    high = settings.retrieval["thresholds"]["t_high"]
    # B6 的 confidence 取所有向量候选最高分，RRF 首位可能是另一个片段。
    would_cite = (response.get("hit_status") == "high" and response.get("degraded") is False
                  and response.get("mode_used") in ("hybrid", "vector")
                  and (response.get("confidence") or 0) >= high and bool(results)
                  and (results[0].get("vector_sim") or 0) >= high
                  and results[0].get("override_status", "active") in ("active", "version_scoped"))
    if would_cite:
        blocked = _blocked_decision(top)
        if blocked:
            return blocked
        return {"action": "cite", "sources": [results[0]], "message": ""}
    return {"action": "review", "sources": [],
            "message": "仅有部分相关参考，可能与当前版本或场景不符。请补充信息或转人工复核。"}
