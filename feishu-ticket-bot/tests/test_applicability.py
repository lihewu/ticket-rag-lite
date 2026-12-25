import json

import httpx

from app.ai.quality_gate import Decision, applicability_block, reply_context
from app.kb.rag_client import RagClient


def item(**updates):
    value = dict(product="运维网关", knowledge_key="qa-example", content_revision="e" * 64,
                 vector_sim=0.9, override_status="active", content="RESTRICTED_RAW_BODY",
                 images=["kb_assets://example/a.png"])
    value.update(updates)
    return value


def response(applicability=None, **changes):
    first = item()
    if applicability is not None:
        first["applicability"] = applicability
    value = dict(hit_status="high", confidence=0.91, mode_used="hybrid", degraded=False,
                 results=[first, item(knowledge_key="second")])
    value.update(changes)
    return value


def test_applicability_blocks_citation_and_matches_root_actions():
    incompatible = response({"relation": "incompatible", "direct_citation_allowed": False,
                             "block_action": "review", "reason": "仅适用其他版本"})
    decision = reply_context(incompatible, "AISIAM", 0.75)
    assert decision.action == "review" and "RESTRICTED" not in str(decision)
    assert decision.sources and all(ref["action_taken"] == "review" for ref in decision.sources)
    for relation, reason in (("insufficient_evidence", "资料未标注适用版本"),
                             ("ambiguous_patch", "补丁信息不完整"),
                             ("filter_conflict", "版本冲突"),
                             ("multi_version_partial", "多版本")):
        resp = response({"relation": relation, "direct_citation_allowed": False,
                         "block_action": "clarify", "reason": reason})
        decision = reply_context(resp, "AISIAM", 0.75)
        assert decision.action == "clarify" and decision.sources == ()
        assert applicability_block(resp["results"][0]) == "clarify"
    allowed = response({"relation": "exact", "direct_citation_allowed": True, "block_action": "allow"})
    decision = reply_context(allowed, "AISIAM", 0.75)
    assert decision.action == "cite" and len(decision.sources) == 1
    assert decision.sources[0]["action_taken"] == "cite"
    # legacy responses without applicability preserve the old threshold contract
    assert reply_context(response(), "AISIAM", 0.75).action == "cite"


def test_applicability_never_overrides_thresholds_product_or_degradation():
    exact = {"relation": "exact", "direct_citation_allowed": True, "block_action": "allow"}
    # product boundary remains first
    assert reply_context(response(exact), "老版本4A", 0.75).action == "unavailable"
    # degraded / bm25 / low confidence / low vector sim are never elevated to cite
    for change in (dict(degraded=True), dict(mode_used="bm25"), dict(hit_status="low"),
                   dict(confidence=0.70), dict(results=[item(vector_sim=0.70, applicability=exact)])):
        decision = reply_context(response(exact, **change), "AISIAM", 0.75)
        assert decision.action != "cite"
    # filter conflict is clarify even under low status, never silent guess
    conflict = response({"relation": "filter_conflict", "direct_citation_allowed": False,
                         "block_action": "clarify"}, hit_status="low", confidence=None, mode_used="bm25")
    assert reply_context(conflict, "AISIAM", 0.75).action == "clarify"


def test_rag_client_preserves_version_product_and_reads_applicability():
    captured = []

    def handler(request):
        payload = json.loads(request.content)
        captured.append(payload)
        return httpx.Response(200, json=response({
            "relation": "incompatible", "direct_citation_allowed": False,
            "block_action": "review", "reason": "仅适用其他版本"}, hit_status="low",
            mode_used="bm25", confidence=None))

    cfg = {"search_timeout_sec": 5, "t_high": 0.75}
    event = type("Event", (), dict(product="运维网关", version="V6.0.11", component="ogw"))()
    client = RagClient(cfg, httpx.MockTransport(handler))
    try:
        decision = client.lookup(event, "端工具代填是否支持")
    finally:
        client.close()
    assert decision.action == "review"
    payload = captured[0]
    assert payload["filters"] == {"product": ["运维网关"]}
    assert payload["scenario"] == {"product": "运维网关", "version": "V6.0.11", "component": "ogw"}
    assert payload["mode"] == "bm25"
    assert "password" not in json.dumps(payload).lower()
