from contextlib import closing
import copy

import pytest

from src import authority, db
from src.config import settings, _validate_authority
from src.retriever import Retriever


DEMO_WORKBOOK = "inbox://manuals/demo-workbook-6.0.11.md"
DEMO_DEPLOY = "corpus://manuals/demo-deploy-6.0.11.md"
DEMO_A_GUIDE = "corpus://manuals/demo-guide.md"
DEMO_FAQ_COLLECTION = "corpus://manuals/demo-faq-collection.md"
DEMO_RETROSPECTIVE = "corpus://manuals/demo-retrospective.md"
DEMO_SOURCE_RULES = {
    "workbook_sources": [DEMO_WORKBOOK],
    "formal_deploy_manuals": [DEMO_DEPLOY],
    "a_sources": [DEMO_A_GUIDE],
    "manual_faq_sources": [DEMO_FAQ_COLLECTION],
    "manual_faq_section_rules": [
        {"rel_path": DEMO_A_GUIDE, "title_prefix": "五、FAQ经验"},
    ],
    "d_sources": [DEMO_RETROSPECTIVE],
}


def cfg(enabled=True):
    value = copy.deepcopy(settings.retrieval["authority_rerank"])
    value["enabled"] = enabled
    value["source_rules"] = copy.deepcopy(DEMO_SOURCE_RULES)
    return value


def row(rel_path="inbox://faqs/helpdesk/AISIAM/demo.md", doc_type="faq", version="all",
        title="问题", content="内容", base=0.5):
    return {"rel_path": rel_path, "doc_type": doc_type, "product": "AISIAM", "version": version,
            "component": "", "title_path": title, "content": content, "base_rrf_score": base}


def test_version_and_intent_analysis_ignore_db_and_os_versions():
    assert authority.normalize_version("V6.0.4 SP10") == "6.0.4_sp10"
    assert authority.normalize_version("v6.0.11-REP") == "6.0.11_rep"
    assert authority.extract_query_versions("V6.0.11 登录认证 TP95") == ["6.0.11"]
    assert authority.extract_query_versions("数据库版本 8.0.17") == []
    assert authority.extract_query_versions("MySQL 8.0.17 版本支持吗") == []
    assert authority.extract_query_versions("操作系统版本 7 支持吗") == []
    assert authority.extract_query_versions("V6.0.0 和 V6.0.4 有什么区别") == ["6.0.0", "6.0.4"]
    assert authority.extract_query_versions("ping", filters={"version": ["V6.0.11"]}) == ["6.0.11"]
    assert authority.classify_intent("ais-apmc 依赖哪些组件？")["intent"] == "architecture_dependency"
    assert authority.classify_intent("数据库指令通道管理端口和业务端口有什么区别？")["intent"] == "network_port"
    assert authority.classify_intent("Windows 图形网关一台能支持多少人同时使用？")["intent"] == "hardware_capacity"
    assert authority.classify_intent("ogw 数据库初始化用哪个脚本？")["intent"] == "deployment_install"
    assert authority.classify_intent("磐维支持哪种数据库兼容模式？")["intent"] == "version_compatibility"
    assert authority.classify_intent("V6.0.11 登录认证 TP95 实测是多少？")["intent"] == "historical_performance"
    assert authority.classify_intent("APMC 安装后启动报错怎么办")["intent"] == "troubleshooting"


def test_source_profiles_and_factors():
    config = cfg()
    info = authority.analyze_query("数据库指令通道管理端口和业务端口有什么区别？")
    workbook = DEMO_WORKBOOK
    r = row(workbook, "manual", "V6.0.11", "网络开通!127-128 > ogw-databaseChannel 端口与访问方向",
            "网络开通 服务分类：指令通道；默认管理端口20245，业务端口动态产生", base=0.5)
    p = authority.evaluate(r, info, config, 0.5)
    assert p["source_grade"] == "S" and p["source_section"] == "网络开通"
    assert p["intent_relation"] == "matched" and p["intent_factor"] == 1.15
    assert p["authority_factor"] == 1.45 and p["bounded"] is True

    # mixed sheet switches source grade by intent, no double reward
    r = row(workbook, "manual", "V6.0.11", "AISIAM组件清单&资源预估!13 > ais-apmc 依赖与硬件要求",
            "组件：ais-apmc；分布式高可用：ingress/TAPI+nacos", base=0.5)
    arch = authority.evaluate(r, authority.analyze_query("ais-apmc 依赖哪些组件？"), config, 0.5)
    assert arch["source_grade"] == "S" and arch["source_rule"] == "workbook.component_dependency"
    assert arch["intent_factor"] == 1.0 and arch["intent_relation"] == "source_grade_switched"
    hw = authority.evaluate(r, authority.analyze_query("一套部署需要多少内存和CPU？"), config, 0.5)
    assert hw["source_grade"] == "A" and hw["source_rule"] == "workbook.component_hardware"
    assert hw["intent_factor"] == 1.0

    # inline evidence version differs from the document label -> not exact
    r = row(workbook, "manual", "V6.0.11", "系统&DB支持!12 > 数据库支持 磐维 2",
            "表列产品发布版本：V6.0.4_SP10；按表列版本和条件核对。", base=0.5)
    p = authority.evaluate(r, authority.analyze_query("V6.0.11 支持哪些数据库？"), config, 0.5)
    assert p["version_relation"] == "mismatch" and p["version_factor"] == 0.8
    assert p["matched_version"] == "6.0.4_sp10" and p["version_evidence_source"] == "inline_evidence"
    p = authority.evaluate(r, authority.analyze_query("V6.0.4 SP10 支持哪些数据库？"), config, 0.5)
    assert p["version_relation"] == "exact" and p["version_factor"] == 1.1
    p = authority.evaluate(r, authority.analyze_query("V6.0.4 SP11 支持哪些数据库？"), config, 0.5)
    assert p["version_relation"] == "mismatch"

    # FAQ is C, unverified; manual FAQ collection is C; ticket is D; formal deployment manual is S
    faq = authority.evaluate(row(), authority.analyze_query("登录报错"), config, 0.5)
    assert faq["source_grade"] == "C" and faq["source_grade"] == "C"
    assert authority.evaluate(row() | {"version": "all"}, authority.analyze_query("V6.0.11 登录报错？"),
                              config, 0.5)["version_relation"] == "unknown_label"
    faq_collection = row(DEMO_FAQ_COLLECTION, "manual", "all", "运维类", "报错", 0.5)
    assert authority.evaluate(faq_collection, authority.analyze_query("启动报错"), config, 0.5)["source_grade"] == "C"
    guide_normal = row(DEMO_A_GUIDE, "manual", "all", "二、操作步骤", "配置步骤", 0.5)
    assert authority.evaluate(guide_normal, authority.analyze_query("怎么配置"), config, 0.5)["source_grade"] == "A"
    guide_faq = row(DEMO_A_GUIDE, "manual", "all", "五、FAQ经验 > 常见问题", "报错", 0.5)
    guide_faq_eval = authority.evaluate(guide_faq, authority.analyze_query("启动报错"), config, 0.5)
    assert guide_faq_eval["source_grade"] == "C" and guide_faq_eval["source_rule"] == "manual_faq_experience"
    ticket = row("inbox://tickets/a.md", "ticket", "unknown", "工单", "现场处理", 0.5)
    assert authority.evaluate(ticket, authority.analyze_query("报错"), config, 0.5)["source_grade"] == "D"
    deploy = row(DEMO_DEPLOY, "manual", "V6.0.11", "安装部署", "安装步骤", 0.5)
    assert authority.evaluate(deploy, authority.analyze_query("安装部署步骤"), config, 0.5)["source_grade"] == "S"
    retrospective = row(DEMO_RETROSPECTIVE, "manual", "all", "复盘", "现场", 0.5)
    assert authority.evaluate(retrospective, authority.analyze_query("上线问题"), config, 0.5)["source_grade"] == "D"

    # relevance window keeps low-relevance candidates neutral
    low = authority.evaluate(row(base=0.05), authority.analyze_query("登录报错"), config, 0.5)
    assert low["in_relevance_window"] is False and low["authority_factor"] == 1.0


def test_authority_rerank_explainable_and_toggle():
    with closing(db.connect(":memory:")) as conn:
        db.init_db(conn)
        with db.transaction(conn):
            for i, (rel, doc_type, text, title) in enumerate([
                ("inbox://faqs/helpdesk/AISIAM/faq.md", "faq", "端口 数据库指令通道 配置", "端口配置"),
                (DEMO_WORKBOOK, "manual", "网络开通 数据库指令通道 管理端口20245 业务端口动态", "网络开通!127"),
            ], 1):
                conn.execute(
                    """INSERT INTO files(rel_path,abs_path,file_type,doc_type,product,version,sha256,mtime,updated_at)
                       VALUES (?,?,'md',?,'AISIAM',?,'demo',0,'today')""",
                    (rel, rel, doc_type, "V6.0.11" if i == 2 else "all"))
                db.insert_chunk(conn, i, 0, text, title_path=title)
        rows = conn.execute("SELECT id FROM chunks ORDER BY id").fetchall()
        faq_id, wb_id = rows[0]["id"], rows[1]["id"]
        ranked = [
            {"chunk_id": faq_id, "base_rrf_score": 0.6875, "feedback_factor": 1.0, "score": 0.6875},
            {"chunk_id": wb_id, "base_rrf_score": 0.5833, "feedback_factor": 1.0, "score": 0.5833},
        ]
        engine = Retriever(conn, authority=cfg(True))
        assert engine._apply_authority(ranked, "数据库指令通道管理端口", None, None) is True
        assert ranked[0]["chunk_id"] == wb_id and ranked[0]["original_rank"] == 2
        assert ranked[1]["original_rank"] == 1
        info = ranked[0]["authority_rerank"]
        assert info["source_grade"] == "S" and info["intent"] == "network_port"
        assert info["source_factor"] == 1.3 and info["authority_factor"] == 1.45
        assert info["base_rrf_score"] == 0.5833 and info["feedback_factor"] == 1.0
        assert info["final_score"] == pytest.approx(0.5833 * 1.45, abs=1e-4)
        assert info["final_rank"] == 1 and info["original_rank"] == 2
        assert info["trigger_basis"]
        # feedback_factor is multiplied exactly once with base RRF and authority factor
        fb_ranked = [
            {"chunk_id": faq_id, "base_rrf_score": 0.6875, "feedback_factor": 1.0, "score": 0.6875},
            {"chunk_id": wb_id, "base_rrf_score": 0.5833, "feedback_factor": 0.9, "score": 0.5833 * 0.9},
        ]
        assert engine._apply_authority(fb_ranked, "数据库指令通道管理端口", None, None) is True
        fb_item = next(r for r in fb_ranked if r["chunk_id"] == wb_id)
        assert fb_item["authority_rerank"]["feedback_factor"] == 0.9
        assert fb_item["authority_rerank"]["final_score"] == pytest.approx(0.5833 * 0.9 * 1.45, abs=1e-4)
        # disabled: no changes, no explainability fields
        off = [{"chunk_id": faq_id, "base_rrf_score": 0.6875, "feedback_factor": 1.0, "score": 0.6875},
               {"chunk_id": wb_id, "base_rrf_score": 0.5833, "feedback_factor": 1.0, "score": 0.5833}]
        assert Retriever(conn, authority=cfg(False))._apply_authority(
            off, "数据库指令通道管理端口", None, None) is False
        assert off == [{"chunk_id": faq_id, "base_rrf_score": 0.6875, "feedback_factor": 1.0, "score": 0.6875},
                       {"chunk_id": wb_id, "base_rrf_score": 0.5833, "feedback_factor": 1.0, "score": 0.5833}]


def test_authority_config_validation():
    _validate_authority(cfg(False))
    for mutate in (
        lambda c: c.update(enabled="yes"),
        lambda c: c.update(min_authority_factor=0),
        lambda c: c.update(max_authority_factor=0.5),
        lambda c: c.update(relevance_window_ratio=0),
        lambda c: c["source_factors"].update(S=0),
        lambda c: c["version_factors"].pop("exact"),
        lambda c: c["intent_factors"].update(extra=1),
    ):
        bad = cfg()
        mutate(bad)
        with pytest.raises(ValueError):
            _validate_authority(bad)


def test_local_source_rules_loading_and_missing_fallback(tmp_path):
    missing = tmp_path / "absent.yaml"
    empty_rules = authority.load_source_rules(missing)
    assert all(not empty_rules[k] for k in (
        "workbook_sources", "formal_deploy_manuals", "a_sources",
        "manual_faq_sources", "d_sources", "manual_faq_section_rules"))
    fallback_cfg = copy.deepcopy(settings.retrieval["authority_rerank"])
    fallback_cfg["enabled"] = True
    fallback_cfg["source_rules"] = empty_rules
    manual_eval = authority.evaluate(row(DEMO_DEPLOY, "manual", "V6.0.11", "安装", "步骤", 0.5),
                                     authority.analyze_query("安装步骤"), fallback_cfg, 0.5)
    assert manual_eval["source_grade"] == "B" and manual_eval["source_rule"] == "manual_unclassified"

    local_yaml = tmp_path / "authority_sources.local.yaml"
    local_yaml.write_text(
        f"""
workbook_sources:
  - "{DEMO_WORKBOOK}"
formal_deploy_manuals:
  - "{DEMO_DEPLOY}"
a_sources:
  - "{DEMO_A_GUIDE}"
manual_faq_sources:
  - "{DEMO_FAQ_COLLECTION}"
manual_faq_section_rules:
  - rel_path: "{DEMO_A_GUIDE}"
    title_prefix: "五、FAQ经验"
d_sources:
  - "{DEMO_RETROSPECTIVE}"
""",
        encoding="utf-8",
    )
    loaded = authority.load_source_rules(local_yaml)
    assert DEMO_WORKBOOK in loaded["workbook_sources"]
    assert DEMO_DEPLOY in loaded["formal_deploy_manuals"]
    assert DEMO_A_GUIDE in loaded["a_sources"]
    assert DEMO_FAQ_COLLECTION in loaded["manual_faq_sources"]
    assert loaded["manual_faq_section_rules"] == ((DEMO_A_GUIDE, "五、FAQ经验"),)
    assert DEMO_RETROSPECTIVE in loaded["d_sources"]

    active_cfg = copy.deepcopy(settings.retrieval["authority_rerank"])
    active_cfg["enabled"] = True
    active_cfg["source_rules"] = loaded
    wb_eval = authority.evaluate(
        row(DEMO_WORKBOOK, "manual", "V6.0.11", "网络开通!127 > 端口", "默认端口", 0.5),
        authority.analyze_query("端口"), active_cfg, 0.5)
    assert wb_eval["source_grade"] == "S" and wb_eval["source_section"] == "网络开通"
    wb_app = authority.evaluate_applicability(
        row(DEMO_WORKBOOK, "manual", "V6.0.11", "系统&DB支持!12 > 数据库支持",
            "表列产品发布版本：V6.0.4_SP10；按条件核对。"),
        authority.analyze_query("V6.0.11 支持哪些数据库"),
        source_rules=loaded,
    )
    assert wb_app["relation"] == "incompatible" and wb_app["version_evidence_source"] == "inline_evidence"

    with pytest.raises(ValueError):
        authority.normalize_source_rules({"unknown_key": []})
    with pytest.raises(ValueError):
        authority.normalize_source_rules({"manual_faq_section_rules": [{"rel_path": DEMO_A_GUIDE}]})
    with pytest.raises(ValueError):
        authority.normalize_source_rules({"a_sources": "not-a-list"})


def test_faq_collection_not_penalized_for_troubleshooting_without_error_keyword_in_title():
    config = cfg()
    q_info = authority.analyze_query("新4A下载文件到99%失败，网盘FAQ处置方案")
    item = row(DEMO_FAQ_COLLECTION, "faq", "all", "配置类 > Nginx > 上传下载限制", "client_max_body_size 10240M", 0.5)
    ev = authority.evaluate(item, q_info, config, 0.5)
    assert ev["source_grade"] == "C"
    assert ev["intent_relation"] == "neutral" and ev["intent_factor"] == 1.0
