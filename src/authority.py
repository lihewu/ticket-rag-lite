"""可解释的来源权威性 × 产品版本 × 问题类型重排。

只在现有双路召回候选池内、截取 top_k 之前调整排序；不修改 BM25、向量相似度、
基础 RRF、反馈因子或置信度规则。关闭时调用方完全不进入本模块。
"""
from pathlib import Path
import re

import yaml

GRADES = ("S", "A", "B", "C", "D")

DEFAULT_LOCAL_SOURCES_PATH = Path(__file__).resolve().parent.parent / "authority_sources.local.yaml"
_SOURCE_SET_KEYS = (
    "workbook_sources",
    "formal_deploy_manuals",
    "a_sources",
    "manual_faq_sources",
    "d_sources",
)
_SOURCE_RULE_KEYS = (*_SOURCE_SET_KEYS, "manual_faq_section_rules")
_EMPTY_SOURCE_RULES = {
    **{key: frozenset() for key in _SOURCE_SET_KEYS},
    "manual_faq_section_rules": (),
}
_LOCAL_CACHE = {}


def normalize_source_rules(raw):
    """校验并规范化本地来源分级名单；缺失时返回空规则集。"""
    if raw is None:
        return dict(_EMPTY_SOURCE_RULES)
    if not isinstance(raw, dict):
        raise ValueError("source_rules 必须是映射")
    unknown = [k for k in raw if k not in _SOURCE_RULE_KEYS]
    if unknown:
        raise ValueError(f"source_rules 含未知键: {unknown}")
    result = {}
    for key in _SOURCE_SET_KEYS:
        value = raw.get(key)
        if value is None:
            result[key] = frozenset()
            continue
        if not isinstance(value, (list, tuple, set, frozenset)):
            raise ValueError(f"source_rules.{key} 必须是字符串列表")
        items = set()
        for item in value:
            if not isinstance(item, str) or not item.strip():
                raise ValueError(f"source_rules.{key} 包含非字符串或空项")
            items.add(item.strip())
        result[key] = frozenset(items)
    raw_sections = raw.get("manual_faq_section_rules")
    if raw_sections is None:
        result["manual_faq_section_rules"] = ()
    else:
        if not isinstance(raw_sections, (list, tuple)):
            raise ValueError("source_rules.manual_faq_section_rules 必须是列表")
        sections = []
        for entry in raw_sections:
            if isinstance(entry, dict):
                if set(entry.keys()) != {"rel_path", "title_prefix"}:
                    raise ValueError("manual_faq_section_rules 项必须包含 rel_path 和 title_prefix")
                rel_path, title_prefix = entry["rel_path"], entry["title_prefix"]
            elif isinstance(entry, tuple) and len(entry) == 2:
                rel_path, title_prefix = entry
            else:
                raise ValueError("manual_faq_section_rules 项格式无效")
            if (not isinstance(rel_path, str) or not rel_path.strip()
                    or not isinstance(title_prefix, str) or not title_prefix.strip()):
                raise ValueError("manual_faq_section_rules 的 rel_path 与 title_prefix 必须为非空字符串")
            sections.append((rel_path.strip(), title_prefix.strip()))
        result["manual_faq_section_rules"] = tuple(sections)
    return result


def load_source_rules(path=None):
    """按修改时间与大小缓存加载本机来源分级配置文件；文件不存在则返回空规则集。"""
    target = Path(path) if path is not None else DEFAULT_LOCAL_SOURCES_PATH
    if not target.exists():
        return dict(_EMPTY_SOURCE_RULES)
    resolved = target.resolve()
    stat = resolved.stat()
    cache_key = str(resolved)
    signature = (stat.st_mtime_ns, stat.st_size)
    cached = _LOCAL_CACHE.get(cache_key)
    if cached is not None and cached[0] == signature:
        return cached[1]
    data = yaml.safe_load(resolved.read_text(encoding="utf-8-sig"))
    rules = normalize_source_rules(data or {})
    _LOCAL_CACHE[cache_key] = (signature, rules)
    return rules


def _resolve_source_rules(source_rules=None, config=None):
    if source_rules is not None:
        return normalize_source_rules(source_rules)
    if isinstance(config, dict) and config.get("source_rules") is not None:
        return normalize_source_rules(config.get("source_rules"))
    return load_source_rules()

# 新导入 V6.0.11 工作簿按工作表/章节细分。
WORKBOOK_SECTIONS = {
    "网络开通": ("S", "workbook.network_opening", ["network_port"]),
    "系统&DB支持": ("S", "workbook.system_db_matrix", ["version_compatibility"]),
    "Oracle合库说明": ("S", "workbook.oracle_mapping", ["version_compatibility"]),
    "Mysql建库说明": ("S", "workbook.mysql_scripts", ["deployment_install", "version_compatibility"]),
    "网关性能指标": ("A", "workbook.gateway_performance", ["hardware_capacity", "historical_performance"]),
    "使用量评估": ("A", "workbook.usage_estimate", ["hardware_capacity"]),
    "IAM性能指标": ("B", "workbook.iam_historical_performance", ["historical_performance"]),
    "阅读说明": ("B", "workbook.reading_notes", []),
}

INTENT_RULES = (
    ("troubleshooting", re.compile(
        r"报错|错误|失败|异常|无法|启动不了|崩溃|故障|排障|排查|日志|定位|"
        r"error|exception|fail(?:ed|ure)?|crash|troubleshoot|debug", re.I)),
    ("historical_performance", re.compile(
        r"tp9\d|tps|qps|压测|性能|吞吐|延迟|耗时|基准|benchmark|latency|throughput|performance", re.I)),
    ("network_port", re.compile(
        r"端口|网络开通|开通|放通|放行|防火墙|访问方向|方向|监听|ip地址|port|firewall|direction", re.I)),
    ("architecture_dependency", re.compile(
        r"依赖|组件|架构|服务清单|服务列表|由哪些|包含哪些|组成|调用关系|哪些服务|哪些组件|"
        r"depend|component|architecture", re.I)),
    ("hardware_capacity", re.compile(
        r"硬件|容量|资源估算|资源测算|内存|cpu|磁盘|存储|并发|同时使用|同时在线|多少人|多少台|"
        r"用户数|配置要求|估算|测算|capacity|hardware|memory|disk|concurrency", re.I)),
    ("version_compatibility", re.compile(
        r"兼容|适配|支持|版本矩阵|版本|操作系统|数据库版本|合库|匹配|"
        r"compatible|compatibility|support|matrix", re.I)),
    ("deployment_install", re.compile(
        r"安装|部署|建库|初始化|脚本|配置|启动|升级|步骤|install|deploy|setup|configuration", re.I)),
)

_VERSION_QUAL = r"(?:[._\-\s]?(?:sp|rep|patch|hf|p)\d*)*"
_VERSION_CORE = r"\d+(?:\.\d+){1,3}" + _VERSION_QUAL
_V_PREFIX = re.compile(r"(?<![A-Za-z0-9.])[Vv](" + _VERSION_CORE + r")", re.I)
_CN_PREFIX = re.compile(r"(?:产品版本|系统版本|版本号?)(?:为|是)?\s*[:：]?\s*(" + _VERSION_CORE + r")", re.I)
_CN_SUFFIX = re.compile(r"(?<![\d.])(" + _VERSION_CORE + r")\s*(?:版本|版)")
# 数据库/操作系统/依赖包/IP 的版本号不是产品版本。
_NON_PRODUCT_CONTEXT = re.compile(
    r"(?:mysql|oracle|postgres(?:ql)?|数据库|操作系统|centos|windows|linux|jdk|java|nginx|redis|nacos|"
    r"tomcat|内核|kernel|依赖包|驱动|ip地址|ip|bclinux|ctyunos|欧拉|麒麟|统信|release)\s*"
    r"(?:版本|版本号|for|\s)*\s*[:：]?\s*$", re.I)
_INLINE_TABLE_VERSION = re.compile(r"表列产品发布版本\s*[:：]\s*([A-Za-z0-9._\-\s]+?)(?=[；;。，,\s]|$)")
_INLINE_N_VERSION = re.compile(r"(\d+\.\d+(?:\.\d+)?)\s*版本")


def normalize_version(value):
    if value is None:
        return ""
    text = str(value).strip().lower()
    if not text or text in ("all", "unknown"):
        return ""
    text = re.sub(r"^v(?=\d)", "", text)
    text = re.sub(r"[\s\-]+", "_", text)
    return text.strip("_")


def base_version(value):
    match = re.match(r"\d+(?:\.\d+)+", value or "")
    return match.group(0) if match else ""


def _context_versions(context):
    found = []
    value = (context or {}).get("version")
    values = value if isinstance(value, list) else [value]
    for item in values:
        norm = normalize_version(item)
        if norm and norm not in found:
            found.append(norm)
    return found


def _text_versions(query):
    found = []
    text = query or ""
    for pattern in (_V_PREFIX, _CN_PREFIX, _CN_SUFFIX):
        for match in pattern.finditer(text):
            prefix = text[max(0, match.start() - 24):match.start()]
            if _NON_PRODUCT_CONTEXT.search(prefix):
                continue
            norm = normalize_version(match.group(1))
            if norm and norm not in found:
                found.append(norm)
    return found


def extract_query_versions(query, filters=None, scenario=None):
    found = []
    for context in (filters or {}, scenario or {}):
        for norm in _context_versions(context):
            if norm not in found:
                found.append(norm)
    for norm in _text_versions(query):
        if norm not in found:
            found.append(norm)
    return found


def classify_intent(query):
    text = query or ""
    for intent, pattern in INTENT_RULES:
        if pattern.search(text):
            return {"intent": intent, "basis": "keyword_rule"}
    return {"intent": "general", "basis": "default"}


def analyze_query(query, filters=None, scenario=None):
    filter_versions = _context_versions(filters)
    scenario_versions = _context_versions(scenario)
    text_versions = _text_versions(query)
    versions = []
    for value in (*filter_versions, *scenario_versions, *text_versions):
        if value not in versions:
            versions.append(value)
    conflict = ""
    context_versions = list(dict.fromkeys([*filter_versions, *scenario_versions]))
    if filter_versions and scenario_versions and not (set(filter_versions) & set(scenario_versions)):
        conflict = "筛选条件中的版本与场景版本不一致，请确认目标版本"
    elif context_versions and text_versions and not (set(context_versions) & set(text_versions)):
        conflict = "问题中的版本与筛选/场景指定的版本不一致，请确认目标版本"
    return {
        "intent": classify_intent(query)["intent"],
        "intent_basis": classify_intent(query)["basis"],
        "versions": versions,
        "multi_version": len(versions) > 1,
        "query": query or "",
        "text_versions": text_versions,
        "filter_versions": filter_versions,
        "scenario_versions": scenario_versions,
        "version_conflict": bool(conflict),
        "conflict_reason": conflict,
    }


def workbook_section(title_path, content=""):
    for part in (title_path or "").split(" > "):
        name = part.split("!")[0].strip()
        if name in WORKBOOK_SECTIONS or name == "AISIAM组件清单&资源预估":
            return name
    match = re.search(r"来源行\s*([^!\n]+)!", content or "")
    return match.group(1).strip() if match else ""


def _evidence_versions(row, section):
    content = row["content"] or ""
    inline = []
    if section == "系统&DB支持":
        inline = [normalize_version(m.group(1)) for m in _INLINE_TABLE_VERSION.finditer(content)]
    elif section == "IAM性能指标":
        inline = [normalize_version(m.group(1)) for m in _INLINE_N_VERSION.finditer(content)]
    inline = [v for v in inline if v]
    if inline:
        return list(dict.fromkeys(inline)), "inline_evidence"
    outer = normalize_version(row["version"])
    if outer:
        return [outer], "document_label"
    return [], "unknown_or_all_label"


def _version_profile(row, query_info, section, config):
    factors = config["version_factors"]
    requested = query_info["versions"]
    evidence, source = _evidence_versions(row, section)
    base = dict(requested_versions=requested, evidence_versions=evidence,
                evidence_source=source, version_factor=factors["neutral"],
                version_relation="no_request", matched_version="")
    if not requested:
        return base
    if not evidence:
        base.update(version_relation="unknown_label")
        return base
    for req in requested:
        for ev in evidence:
            if req == ev:
                base.update(version_factor=factors["exact"], version_relation="exact",
                            matched_version=ev)
                return base
    for req in requested:
        for ev in evidence:
            if base_version(req) and base_version(req) == base_version(ev):
                q_req = req[len(base_version(req)):].strip("_")
                q_ev = ev[len(base_version(ev)):].strip("_")
                # SP/REP/补丁号不同时保留差异，不把 SP11 当作 SP10。
                if q_req and q_ev and q_req != q_ev:
                    continue
                base.update(version_relation="base_neutral", matched_version=ev)
                return base
    base.update(version_factor=factors["mismatch"], version_relation="mismatch",
                matched_version=",".join(evidence))
    return base


def _infer_evidence_intents(title_path, content):
    text = (title_path or "") + " " + (content or "")[:140]
    tags = []
    for intent, pattern in INTENT_RULES:
        # 历史性能只从标题/明确性能描述取证，避免正文偶然出现的“性能”扩大匹配。
        if intent == "historical_performance":
            target = title_path or ""
        else:
            target = text
        if pattern.search(target):
            tags.append(intent)
    return tags


def _source_profile(row, query_info, config):
    rel = row["rel_path"]
    title = row["title_path"] or ""
    content = row["content"] or ""
    doc_type = row["doc_type"]
    factors = config["source_factors"]
    intent = query_info["intent"]
    section = ""

    def packed(grade, rule, evidence, switch=False, verified=None):
        info = {
            "source_grade": grade, "source_factor": factors[grade], "source_rule": rule,
            "source_section": section, "evidence_intents": evidence, "source_grade_switched": switch,
        }
        if verified is not None:
            info["faq_reviewed"] = verified
        return info

    rules = _resolve_source_rules(config=config)

    # 1) 显式章节规则（新导入工作簿按工作表细分）
    if rel in rules["workbook_sources"]:
        section = workbook_section(title, content)
        if section == "AISIAM组件清单&资源预估":
            evidence = ["architecture_dependency", "hardware_capacity"]
            if intent == "architecture_dependency":
                return packed("S", "workbook.component_dependency", evidence, True)
            if intent == "hardware_capacity":
                return packed("A", "workbook.component_hardware", evidence, True)
            return packed("A", "workbook.component_general", evidence, True)
        if section in WORKBOOK_SECTIONS:
            grade, rule, evidence = WORKBOOK_SECTIONS[section]
            return packed(grade, rule, evidence)
        return packed("B", "workbook.unclassified", [])
    if rel in rules["manual_faq_sources"]:
        return packed("C", "manual_faq_collection", _infer_evidence_intents(title, content), verified=False)
    if any(rel == rule_rel and title.lstrip().startswith(prefix)
           for rule_rel, prefix in rules["manual_faq_section_rules"]):
        return packed("C", "manual_faq_experience", _infer_evidence_intents(title, content), verified=False)
    # 2) 精确资料规则
    if rel in rules["formal_deploy_manuals"]:
        return packed("S", "formal_deployment_manual", _infer_evidence_intents(title, content))
    if rel in rules["a_sources"]:
        return packed("A", "official_usage_or_adaptation_guide", _infer_evidence_intents(title, content))
    if rel.startswith("corpus://scripts/"):
        return packed("A", "official_deployment_script", _infer_evidence_intents(title, content))
    if rel in rules["d_sources"]:
        return packed("D", "field_retrospective", _infer_evidence_intents(title, content))
    # 3) 受控的文档类型回退
    if doc_type == "faq":
        return packed("C", "faq_unverified", _infer_evidence_intents(title, content), verified=False)
    if doc_type == "ticket":
        return packed("D", "ticket_field_experience", _infer_evidence_intents(title, content))
    if doc_type == "manual":
        return packed("B", "manual_unclassified", _infer_evidence_intents(title, content))
    return packed("B", "doc_type_fallback", _infer_evidence_intents(title, content))


def _intent_profile(source, query_info, config):
    factors = config["intent_factors"]
    intent = query_info["intent"]
    evidence = source["evidence_intents"]
    if intent == "general" or not evidence:
        return factors["neutral"], "neutral"
    if source.get("source_grade_switched"):
        # 来源等级已随问题切换，避免对同一事实重复奖励。
        return factors["neutral"], "source_grade_switched"
    if intent in evidence:
        return factors["strong"], "matched"
    # FAQ 来源在排障意图下若标题未含显式报错词，保持中性 1.00，避免被误降权也不越级压过官方手册。
    if intent == "troubleshooting" and source.get("source_rule") in (
        "faq_unverified", "manual_faq_collection", "manual_faq_experience"
    ):
        return factors["neutral"], "neutral"
    return factors["mismatch"], "mismatch"


def evaluate(row, query_info, config, top_base_score):
    """为单个候选计算可解释系数；relevance 窗口外保持中性，不改变原始相关性约束。"""
    source = _source_profile(row, query_info, config)
    version = _version_profile(row, query_info, source["source_section"], config)
    intent_factor, intent_relation = _intent_profile(source, query_info, config)
    raw = source["source_factor"] * version["version_factor"] * intent_factor
    bounded = max(config["min_authority_factor"], min(config["max_authority_factor"], raw))
    base = row["base_rrf_score"]
    window = config["relevance_window_ratio"]
    in_window = base >= top_base_score * window if top_base_score > 0 else True
    factor = bounded if in_window else 1.0
    return {
        "source_grade": source["source_grade"],
        "source_factor": source["source_factor"],
        "source_rule": source["source_rule"],
        "source_section": source["source_section"],
        "version_relation": version["version_relation"],
        "version_factor": version["version_factor"],
        "requested_versions": version["requested_versions"],
        "matched_version": version["matched_version"],
        "version_evidence_source": version["evidence_source"],
        "intent": query_info["intent"],
        "intent_factor": intent_factor,
        "intent_relation": intent_relation,
        "raw_authority_factor": round(raw, 6),
        "authority_factor": round(factor, 6),
        "bounded": in_window and (raw != bounded),
        "in_relevance_window": in_window,
        "trigger_basis": [
            source["source_rule"], f"version:{version['version_relation']}",
            f"intent:{intent_relation}",
            "in_relevance_window" if in_window else "outside_relevance_window",
        ],
    }


def _single_version_relation(requested, evidence):
    if not evidence:
        return "insufficient_evidence", ""
    for ev in evidence:
        if requested == ev:
            return "exact", ev
    for ev in evidence:
        if base_version(requested) and base_version(requested) == base_version(ev):
            q_req = requested[len(base_version(requested)):].strip("_")
            q_ev = ev[len(base_version(ev)):].strip("_")
            # 两侧限定不同（如 SP10/SP11）视为不匹配；仅当一侧缺少限定信息时要求确认。
            if q_req and q_ev and q_req != q_ev:
                continue
            return "ambiguous_patch", ev
    return "incompatible", ",".join(evidence)


def _evidence_caveat(row, query):
    """证据正文明确声明未注明某项信息、不能据此判定时，不将版本适配记录直接当作结论。"""
    content = row.get("content") or ""
    if "不能据此判定" in content and ("模式" in (query or "") or "兼容" in (query or "")):
        if "兼容模式" in content or "不能据此判定模式" in content:
            return "证据正文明确说明未注明具体兼容模式，不能据此判定模式支持"
    return ""


def evaluate_applicability(row, query_info, *, source_rules=None):
    """版本适用性与可引用性判断；独立于重排开关，始终随检索结果输出。

    - 未指定版本：保留通用资料（no_request, 允许沿用原引用门槛）。
    - 指定单一版本：仅精确匹配允许直接引用；补丁信息不完整需澄清；
      缺少可核实版本标签需澄清；明确不匹配只作人工参考。
    - 多版本问题：逐版本归属，不作为单一直接结论自动引用。
    - 文本版本与过滤/场景版本冲突：不静默猜测，要求确认。
    - 证据正文明确声明无法判定所问方面：标记证据不足，不直接引用。
    """
    rules = _resolve_source_rules(source_rules=source_rules)
    requested = list(query_info.get("versions") or [])
    section = workbook_section(row.get("title_path", ""), row.get("content", "")) \
        if row.get("rel_path") in rules["workbook_sources"] else ""
    evidence, source = _evidence_versions(row, section)
    result = {
        "requested_versions": requested,
        "evidence_versions": evidence,
        "version_evidence_source": source,
        "per_version": {},
        "matched_version": "",
        "direct_citation_allowed": False,
        "reference_only": False,
        "block_action": "clarify",
        "reason": "",
        "relation": "no_request",
    }
    if query_info.get("version_conflict"):
        result.update(relation="filter_conflict", block_action="clarify",
                      reason=query_info.get("conflict_reason") or "版本信息与筛选条件冲突，请确认目标版本")
    elif not requested:
        result.update(relation="no_request", direct_citation_allowed=True, block_action="allow",
                      reason="未指定产品版本，不限制通用资料")
    elif len(requested) > 1:
        per = {req: _single_version_relation(req, evidence)[0] for req in requested}
        relations = set(per.values())
        if not evidence:
            relation = "multi_version_insufficient"
        elif relations == {"incompatible"}:
            relation = "multi_version_incompatible"
        elif relations == {"exact"}:
            relation = "multi_version_exact"
        else:
            relation = "multi_version_partial"
        result.update(relation=relation, per_version=per, block_action="clarify", reference_only=True,
                      reason="多版本问题需分别归属证据，请分版本确认或转人工复核")
    else:
        relation, matched = _single_version_relation(requested[0], evidence)
        result["per_version"] = {requested[0]: relation}
        result["matched_version"] = matched
        if relation == "exact":
            result.update(relation="exact", direct_citation_allowed=True, block_action="allow",
                          reason=f"证据版本与询问版本一致（{matched}）")
        elif relation == "ambiguous_patch":
            result.update(relation="ambiguous_patch", block_action="clarify", reference_only=True,
                          reason=f"版本补丁/分支信息不完整（证据：{matched or '、'.join(evidence)}；询问：{requested[0]}），请确认具体 SP/REP 版本")
        elif relation == "insufficient_evidence":
            result.update(relation="insufficient_evidence", block_action="clarify", reference_only=True,
                          reason=f"资料未标注可核实的适用版本，无法确认适用于 {requested[0]}")
        else:
            result.update(relation="incompatible", block_action="review", reference_only=True,
                          reason=f"证据仅适用于其他版本（{matched}），不能作为 {requested[0]} 的直接结论；仅可作标明范围的人工参考")
    caveat = _evidence_caveat(row, query_info.get("query", ""))
    if caveat and not query_info.get("version_conflict"):
        result["version_relation_before_caveat"] = result.get("relation")
        result.update(relation="evidence_insufficient", direct_citation_allowed=False,
                      block_action="clarify", reference_only=True, reason=caveat, evidence_caveat=caveat)
    return result
