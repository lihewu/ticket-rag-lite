"""Bot 调用侧的显式范围与引用策略。检索接口和原始评分不变。"""
from src.config import settings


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


def reply_context(response):
    """仅将允许引用的内容交给生成端。low 和 no_match 不透传候选片段。"""
    if response.get("hit_status") == "no_match":
        return {"action": "clarify", "sources": [],
                "message": "知识库暂无匹配依据。请补充产品版本、组件及脱敏报错，或转人工处理。"}
    results = response.get("results") or []
    high = settings.retrieval["thresholds"]["t_high"]
    # B6 的 confidence 取所有向量候选最高分，RRF 首位可能是另一个片段。
    if (response.get("hit_status") == "high" and response.get("degraded") is False
            and response.get("mode_used") in ("hybrid", "vector")
            and (response.get("confidence") or 0) >= high and results
            and (results[0].get("vector_sim") or 0) >= high
            and results[0].get("override_status", "active") in ("active", "version_scoped")):
        return {"action": "cite", "sources": [results[0]], "message": ""}
    return {"action": "review", "sources": [],
            "message": "仅有部分相关参考，可能与当前版本或场景不符。请补充信息或转人工复核。"}
