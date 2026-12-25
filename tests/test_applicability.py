from contextlib import closing
import copy
import json

import numpy as np
import pytest

from src import authority, db
from src.bot_policy import reply_context
from src.config import settings
from src.embedder import Embedder
from src.retriever import Retriever


class Probe(Embedder):
    def __init__(self, vector=(1.0, 0.0)):
        super().__init__(settings)
        self.vector = np.asarray(vector, dtype=np.float32)

    def query(self, conn, text):
        return self.vector


def add_doc(conn, rel_path, doc_type, version, title, content, product="AISIAM", vector=(1, 0)):
    conn.execute(
        """INSERT INTO files(rel_path,abs_path,file_type,doc_type,product,version,sha256,mtime,updated_at)
           VALUES (?,?,'md',?,?,?,'demo',0,'today')""",
        (rel_path, rel_path, doc_type, product, version))
    fid = conn.execute("SELECT id FROM files WHERE rel_path=?", (rel_path,)).fetchone()[0]
    cid = db.insert_chunk(conn, fid, 0, content, title_path=title)
    model = settings.embedding_model
    conn.execute("INSERT OR REPLACE INTO meta VALUES('embedding_model',?)", (model,))
    conn.execute("INSERT OR REPLACE INTO meta VALUES('embedding_dim','2')")
    blob = np.asarray(vector, dtype=np.float32).tobytes()
    conn.execute("INSERT OR IGNORE INTO chunk_embeddings VALUES(?,?,2,?,CURRENT_TIMESTAMP)",
                 (conn.execute("SELECT content_hash FROM chunks WHERE id=?", (cid,)).fetchone()[0], model, blob))
    return cid


DEMO_WORKBOOK = "inbox://manuals/demo-workbook-6.0.11.md"
DEMO_SOURCE_RULES = {"workbook_sources": [DEMO_WORKBOOK]}


def make_engine(conn, enabled=True, rerank=None):
    cfg = copy.deepcopy(settings.retrieval["authority_rerank"])
    cfg["enabled"] = enabled
    cfg["source_rules"] = copy.deepcopy(DEMO_SOURCE_RULES)
    if rerank is None:
        rerank = {"enabled": False}
    return Retriever(conn, Probe(), rerank=rerank, authority=cfg)


def base_response(**overrides):
    item = dict(chunk_id=1, vector_sim=0.93, override_status="active", product="AISIAM",
                knowledge_key="k", content_revision="a" * 64, content="secret-body")
    value = dict(hit_status="high", degraded=False, mode_used="hybrid", confidence=0.93,
                 results=[item, dict(item, chunk_id=2, vector_sim=0.9)])
    value.update(overrides)
    return value


def test_query_version_extraction_edges():
    assert authority.extract_query_versions("MySQL 8.0.17 版本支持吗") == []
    assert authority.extract_query_versions("MySQL 8.0.17 兼容模式") == []
    assert authority.extract_query_versions("Oracle 19c 版本适配") == []
    assert authority.extract_query_versions("操作系统版本 7 支持吗") == []
    assert authority.extract_query_versions("服务器 IP 10.0.0.1 被拦截") == []
    assert authority.extract_query_versions("BCLinux for 欧拉 V21.10 的适配记录") == []
    assert authority.extract_query_versions("CTYunOS release 23.01 1 适配") == []
    assert authority.normalize_version("V6.0.4 SP10") == "6.0.4_sp10"
    assert authority.normalize_version("v6.0.4-sp10") == "6.0.4_sp10"
    assert authority.normalize_version("V6.0.4_SP10") == "6.0.4_sp10"
    assert authority.normalize_version("V6.0.11 REP") == "6.0.11_rep"
    assert authority.normalize_version("v6.0.11-rep") == "6.0.11_rep"
    for q in ("V6.0.4 SP10 支持什么", "v6.0.4-sp10 支持什么", "V6.0.4_SP10 支持什么"):
        assert authority.extract_query_versions(q) == ["6.0.4_sp10"]
    assert authority.extract_query_versions("V6.0.4 SP11 支持什么") == ["6.0.4_sp11"]
    assert authority.extract_query_versions("V6.0.11 登录认证 TP95") == ["6.0.11"]
    assert authority.extract_query_versions("V6.0.0 和 V6.0.4 有什么区别") == ["6.0.0", "6.0.4"]
    info = authority.analyze_query("V6.0.11 支持吗", filters={"version": ["V6.0.4"]})
    assert info["version_conflict"] is True and info["conflict_reason"]
    info = authority.analyze_query("V6.0.11 支持吗", scenario={"version": "V6.0.4"})
    assert info["version_conflict"] is True
    info = authority.analyze_query("V6.0.11 支持吗", filters={"version": ["V6.0.4"]},
                                   scenario={"version": "V6.0.11"})
    assert info["version_conflict"] is True
    info = authority.analyze_query("数据库版本 8.0.17 兼容吗")
    assert info["versions"] == [] and info["version_conflict"] is False


def row(version="all", content="内容", title="问题", rel="inbox://faqs/x.md", doc_type="faq"):
    return dict(version=version, content=content, title_path=title, rel_path=rel, doc_type=doc_type,
                product="AISIAM")


def test_applicability_single_and_multi_versions_and_conflict():
    exact = authority.evaluate_applicability(row("V6.0.11"), authority.analyze_query("V6.0.11 登录报错？"))
    assert exact["relation"] == "exact" and exact["direct_citation_allowed"] is True
    assert exact["block_action"] == "allow" and exact["evidence_versions"] == ["6.0.11"]
    assert exact["per_version"] == {"6.0.11": "exact"}

    sp10 = authority.evaluate_applicability(row("V6.0.4 SP10"), authority.analyze_query("V6.0.4 SP11 支持吗"))
    assert sp10["relation"] == "incompatible" and sp10["direct_citation_allowed"] is False
    assert sp10["block_action"] == "review"
    ambiguous = authority.evaluate_applicability(row("V6.0.4"), authority.analyze_query("V6.0.4 SP10 支持吗"))
    assert ambiguous["relation"] == "ambiguous_patch" and ambiguous["block_action"] == "clarify"
    ambiguous2 = authority.evaluate_applicability(row("V6.0.4 SP10"), authority.analyze_query("V6.0.4 支持吗"))
    assert ambiguous2["relation"] == "ambiguous_patch"
    generic = authority.evaluate_applicability(row("all"), authority.analyze_query("V6.0.11 登录报错？"))
    assert generic["relation"] == "insufficient_evidence" and generic["direct_citation_allowed"] is False
    assert generic["block_action"] == "clarify"
    no_request = authority.evaluate_applicability(row("all"), authority.analyze_query("登录报错怎么办"))
    assert no_request["relation"] == "no_request" and no_request["direct_citation_allowed"] is True
    mismatch = authority.evaluate_applicability(row("V6.0.4"), authority.analyze_query("V6.0.11 登录认证 TP95 实测"))
    assert mismatch["relation"] == "incompatible" and mismatch["reference_only"] is True
    conflict = authority.evaluate_applicability(
        row("V6.0.11"), authority.analyze_query("V6.0.11 登录报错", filters={"version": ["V6.0.4"]}))
    assert conflict["relation"] == "filter_conflict" and conflict["block_action"] == "clarify"
    # evidence text explicitly states the asked attribute (compatibility mode) is not recorded
    caveat_row = row("V6.0.11", "系统与数据库适配记录。数据库：磐维；数据库版本：2；表列产品发布版本：V6.0.9。"
                     "表中未注明磐维数据库的具体兼容模式，不能据此判定模式支持。",
                     "系统&DB支持!12 > 数据库支持 磐维 2", rel=DEMO_WORKBOOK, doc_type="manual")
    caveat = authority.evaluate_applicability(
        caveat_row, authority.analyze_query("磐维支持哪种数据库兼容模式？"),
        source_rules=DEMO_SOURCE_RULES)
    assert caveat["relation"] == "evidence_insufficient" and caveat["direct_citation_allowed"] is False
    assert caveat["block_action"] == "clarify" and "兼容模式" in caveat["reason"]
    # asking only for the recorded version mapping is still allowed
    mapping = authority.evaluate_applicability(
        caveat_row, authority.analyze_query("V6.0.9 磐维对应的表列产品发布版本是什么？"),
        source_rules=DEMO_SOURCE_RULES)
    assert mapping["relation"] == "exact" and mapping["direct_citation_allowed"] is True

    multi_info = authority.analyze_query("V6.0.0 和 V6.0.4 有什么区别")
    assert multi_info["multi_version"] is True
    partial = authority.evaluate_applicability(row("V6.0.4"), multi_info)
    assert partial["relation"] == "multi_version_partial" and partial["direct_citation_allowed"] is False
    assert partial["per_version"] == {"6.0.0": "incompatible", "6.0.4": "exact"}
    multi_mis = authority.evaluate_applicability(row("V6.0.9"), multi_info)
    assert multi_mis["relation"] == "multi_version_incompatible" and multi_mis["direct_citation_allowed"] is False
    multi_ins = authority.evaluate_applicability(row("all"), multi_info)
    assert multi_ins["relation"] == "multi_version_insufficient"

    # inline evidence overrides outer label
    wb_row = row("V6.0.11", "表列产品发布版本：V6.0.4_SP10；按条件核对。", "系统&DB支持!12 数据库支持",
                 rel=DEMO_WORKBOOK, doc_type="manual")
    app = authority.evaluate_applicability(
        wb_row, authority.analyze_query("V6.0.11 支持哪些数据库"),
        source_rules=DEMO_SOURCE_RULES)
    assert app["relation"] == "incompatible" and app["version_evidence_source"] == "inline_evidence"
    assert app["evidence_versions"] == ["6.0.4_sp10"]
    app = authority.evaluate_applicability(
        wb_row, authority.analyze_query("V6.0.4 SP10 支持哪些数据库"),
        source_rules=DEMO_SOURCE_RULES)
    assert app["relation"] == "exact" and app["direct_citation_allowed"] is True


def test_retriever_emits_applicability_independent_of_rerank_and_filters():
    with closing(db.connect(":memory:")) as conn:
        db.init_db(conn)
        with db.transaction(conn):
            exact_id = add_doc(conn, "inbox://faqs/exact.md", "faq", "V6.0.11", "登录认证",
                               "登录认证 TP95 压测 实测 数据 V6.0.11 登录认证", vector=(1, 0))
            generic_id = add_doc(conn, "inbox://faqs/generic.md", "faq", "all", "登录认证",
                                 "登录认证 TP95 压测 实测 历史通用", vector=(1, 0))
            mismatch_id = add_doc(conn, "inbox://faqs/old.md", "faq", "V6.0.4", "登录认证",
                                  "登录认证 TP95 压测 实测 旧版", vector=(1, 0))
            db.bump(conn, "index_version")
        for enabled in (True, False):
            eng = make_engine(conn, enabled=enabled)
            res = eng.search("V6.0.11 登录认证 TP95 实测是多少", 5, "hybrid")
            assert res["mode_used"] == "hybrid" and not res["degraded"]
            assert len(res["results"]) == 3
            assert all("applicability" in r for r in res["results"])
            assert res["applicability_summary"]["requested_versions"] == ["6.0.11"]
            by_id = {r["chunk_id"]: r["applicability"] for r in res["results"]}
            assert by_id[exact_id]["direct_citation_allowed"] is True
            assert by_id[generic_id]["relation"] == "insufficient_evidence"
            assert by_id[mismatch_id]["relation"] == "incompatible"
            # eligibility does not depend on authority_rerank explain fields
            if not enabled:
                assert all("authority_rerank" not in r for r in res["results"])
            json.dumps(res, ensure_ascii=False)
            # exact doc is directly citable under high vector sim; generic/mismatch are not
            exact_resp = dict(res, results=[next(r for r in res["results"] if r["chunk_id"] == exact_id)])
            assert reply_context(exact_resp)["action"] == "cite"
            for blocked_id, expected_action in ((generic_id, "clarify"), (mismatch_id, "review")):
                blocked_resp = dict(res, results=[next(r for r in res["results"] if r["chunk_id"] == blocked_id)])
                ctx = reply_context(blocked_resp)
                assert ctx["action"] == expected_action and not ctx["sources"]
            # conflict in filters forces clarify even when thresholds would cite
            conflict = eng.search("V6.0.11 登录认证 TP95 实测是多少", 5, "hybrid",
                                  filters={"version": ["V6.0.4"]})
            assert conflict["applicability_summary"]["version_conflict"] is True
            assert reply_context(conflict)["action"] == "clarify"
            # non-product dependency versions are not treated as product version requests
            dep = eng.search("MySQL 8.0.17 登录认证 TP95 实测是多少", 5, "hybrid")
            assert dep["applicability_summary"]["requested_versions"] == []
            assert all(r["applicability"]["relation"] == "no_request" for r in dep["results"])


def test_bot_policy_mismatch_never_cited_even_with_high_similarity_and_other_candidate_confidence():
    response = base_response()
    response["results"][0]["applicability"] = {
        "relation": "incompatible", "direct_citation_allowed": False, "block_action": "review", "reason": "仅适用其他版本"}
    ctx = reply_context(response)
    assert ctx["action"] == "review" and ctx["sources"] == [] and "secret-body" not in str(ctx)
    response["results"][0]["applicability"].update(relation="insufficient_evidence", block_action="clarify",
                                                   reason="未标注适用版本")
    ctx = reply_context(response)
    assert ctx["action"] == "clarify" and ctx["sources"] == [] and "secret-body" not in str(ctx)
    response["results"][0]["applicability"].update(relation="filter_conflict", block_action="clarify")
    assert reply_context(response)["action"] == "clarify"
    # allowed applicability still subject to thresholds/mode
    response = base_response()
    response["results"][0]["applicability"] = {"relation": "exact", "direct_citation_allowed": True,
                                               "block_action": "allow"}
    assert reply_context(response)["action"] == "cite"
    for override, expected_action in (({"degraded": True}, "review"), ({"mode_used": "bm25"}, "review"),
                                      ({"hit_status": "low"}, "review"), ({"confidence": 0.74}, "review"),
                                      ({"hit_status": "no_match"}, "clarify")):
        assert reply_context(base_response(**override))["action"] == expected_action
    # low vector_sim on top cannot borrow another candidate's high confidence
    resp = base_response()
    resp["results"][0]["vector_sim"] = 0.70
    resp["results"][1]["vector_sim"] = 0.95
    assert reply_context(resp)["action"] == "review"
    # legacy response without applicability keeps old contract
    assert reply_context(base_response())["action"] == "cite"
