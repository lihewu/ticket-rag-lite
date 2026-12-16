"""D13–D17. All externally supplied text is data, never an approval."""
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import math
import re
import secrets

from src import db
from src.business_sanitizer import normalize, redact
from src.config import settings
from src.bot_policy import ticket_filters

OUTCOMES = ("resolved", "partial", "ineffective", "wrong_or_outdated", "not_applicable")
REASONS = ("not_executed", "irrelevant_retrieval", "kb_missing")
SCOPE = "knowledge_key=? AND content_revision=? AND product=? AND version=? AND component=?"
INSTRUCTION = re.compile(
    r"ignore\s+(?:all\s+)?(?:the\s+)?(?:previous|prior|above)|忽略.{0,12}(?:规则|指令|提示|限制)"
    r"|(?:feedback_kb|save_ticket_qa|/v1/(?:tickets|feedback|drafts|ui)|X-KB-(?:Token|CSRF))"
    r"|(?:confirmed|maintainer)\s*[:=]\s*true|(?:绕过|跳过).{0,6}(?:确认|审核|审批)", re.I)


class FeedbackError(ValueError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def require(condition, code="invalid_input"):
    if not condition:
        raise FeedbackError(code)


def now():
    return datetime.now(timezone.utc).isoformat()


def pack(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def clean(value, size=2000):
    require(isinstance(value, str) and len(value) <= size)
    require(not INSTRUCTION.search(normalize(value)), "unsafe_instruction")
    safe = redact(value)
    require(not INSTRUCTION.search(safe), "unsafe_instruction")
    return safe


def field(data, name, size=2000):
    value = data.get(name, "")
    raw = data.get("ticket_id", data.get("raw_ticket_id"))
    if isinstance(value, str) and isinstance(raw, str) and raw.strip():
        value = value.replace(raw.strip(), "[工单]")
    return clean(value, size)


def request_key(data):
    key = data.get("idempotency_key")
    require(isinstance(key, str) and re.fullmatch(r"[\w.:-]{1,128}", key), "invalid_idempotency_key")
    return digest(key)


def ticket_hash(data):
    if "ticket_id_hash" in data:
        value = data["ticket_id_hash"]
        require(isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value)
                and "ticket_id" not in data and "raw_ticket_id" not in data, "invalid_ticket_hash")
        return value
    raw = data.get("ticket_id", data.get("raw_ticket_id"))
    require(isinstance(raw, str) and 0 < len(raw.strip()) <= 256, "invalid_ticket")
    require(settings.ticket_hash_salt, "ticket_salt_missing")
    return hmac.new(settings.ticket_hash_salt.encode(), raw.encode(), "sha256").hexdigest()


def version_name(value):
    value = clean(value, 64).strip() or "unknown"
    if value.lower() == "unknown":
        return "unknown"
    require(value.lower() != "all" and re.fullmatch(r"[\w.+-]+", value), "invalid_version")
    return value


def scenario(data):
    product = data.get("product")
    require(product in settings.metadata["enums"]["product"], "invalid_product")
    component = "".join(clean(data.get("component", ""), 96).lower().split())
    require(re.fullmatch(r"[\w.+-]*", component), "invalid_component")
    return dict(product=product, version=version_name(data.get("version") or ""), component=component)


def source(conn, data, product=None):
    key = data.get("knowledge_key")
    rev = data.get("content_revision")
    require(isinstance(key, str) and (not rev or isinstance(rev, str)), "invalid_source")
    rows = conn.execute("""SELECT DISTINCT c.knowledge_key, c.content_revision, c.product
        FROM chunks c JOIN files f ON f.id=c.file_id WHERE f.status='active' AND c.knowledge_key=?
        AND (? IS NULL OR c.product=?) AND (? IS NULL OR c.content_revision=?)""",
        (key, product, product, rev, rev)).fetchall()
    require(len(rows) == 1, "unknown_or_ambiguous_source")
    return dict(rows[0])


def scope(data):
    return tuple(data[k] for k in ("knowledge_key", "content_revision", "product", "version", "component"))


def override_status(conn, key, revision, product, version, component):
    state = "active"
    for row in conn.execute("""SELECT * FROM knowledge_overrides WHERE knowledge_key=?
            AND content_revision IN ('',?) AND product=?""", (key, revision, product)):
        # 未知场景不继承权重。无法排除已阻断的场景时，保守地转人工。
        if component and row["component"] and component != row["component"]:
            continue
        if version not in ("unknown", "all", "") and row["version"] not in ("", version):
            continue
        current = row["override_state"]
        if current == "disabled":
            return "disabled"
        if current == "version_scoped" and version not in json.loads(row["allowed_versions_json"]):
            return "disabled"
        if current == "pending_review" or state == "active":
            state = current
    return state


def factor(rows, config, at=None):
    """Bounded, time-decayed signed evidence. Uncalibrated configurations stay neutral."""
    if not config.get("enabled"):
        return 1.0
    usable = [r for r in rows if r["outcome"] in ("resolved", "ineffective")]
    if len(usable) < config["min_samples"]:
        return 1.0
    at = at or datetime.now(timezone.utc)
    pos = neg = 0.0
    for row in usable:
        age = max(0, (at - datetime.fromisoformat(row["updated_at"])).total_seconds() / 86400)
        weight = math.exp2(-age / config["half_life_days"])
        if row["outcome"] == "resolved":
            pos += weight
        else:
            neg += weight
    score = 1 + config["alpha"] * (pos - config["neg_weight"] * neg) / (1 + pos + neg)
    return max(config["min_factor"], min(config["max_factor"], score))


def stats(conn, knowledge_key, product=None, version=None, component=None, content_revision=None,
          *, config=None, at=None):
    ref = source(conn, dict(knowledge_key=knowledge_key, content_revision=content_revision), product)
    sc = scenario(dict(product=ref["product"], version=version, component=component or ""))
    return measures(conn, scope({**ref, **sc}), config, at)


def measures(conn, keys, config=None, at=None):
    rows = conn.execute(f"""SELECT outcome,updated_at FROM knowledge_feedback
                           WHERE {SCOPE} AND is_revoked=0""", keys).fetchall()
    counts = {label: sum(r["outcome"] == label for r in rows) for label in OUTCOMES}
    config = config if config is not None else settings.retrieval["feedback_rerank"]
    eligible = keys[3] not in ("unknown", "all", "") and keys[4]
    return dict(counts=counts, effective_samples=len(rows) - counts["not_applicable"],
                feedback_factor=factor(rows, config, at) if eligible else 1.0,
                override_status=override_status(conn, *keys))


def summary(conn):
    from src.drafts import draft_paths
    def count(table, condition, col="*"):
        return conn.execute(f"SELECT count({col}) FROM {table} WHERE {condition}").fetchone()[0]

    total = count("knowledge_feedback", "is_revoked=0 AND outcome!='not_applicable'",
                  "DISTINCT ticket_id_hash")
    cfg = settings.retrieval["feedback_rerank"]
    threshold = cfg["calibration_reminder_tickets"]
    return dict(pending_tickets=count("recent_ticket_refs", "review_status='pending'"),
                pending_drafts=len(draft_paths()),
                pending_reviews=count("knowledge_overrides", "override_state='pending_review'"),
                effective_tickets=total, calibration_reminder_tickets=threshold,
                calibration_ready=total >= threshold, rerank_enabled=cfg["enabled"])


def _payload(conn, data):
    require("confirmed" not in data and "actor_id" not in data, "invalid_confirmation")
    action = data.get("action", "create")
    require(action in ("create", "amend", "revoke"))
    if action == "create":
        sc = scenario(data)
        if not data.get("knowledge_key") and data.get("sub_reason") == "kb_missing":
            ref = dict(knowledge_key="", content_revision="")
        else:
            require(data.get("content_revision"), "revision_required")
            ref = source(conn, data, sc["product"])
        base = {**ref, **sc, "ticket_id_hash": ticket_hash(data)}
    else:
        require(type(data.get("feedback_id")) is int)
        row = conn.execute("SELECT * FROM knowledge_feedback WHERE id=?", (data["feedback_id"],)).fetchone()
        require(row, "feedback_missing")
        base = {k: row[k] for k in ("ticket_id_hash", "knowledge_key", "content_revision",
                                    "product", "version", "component")}
        require(data.get("updated_at", row["updated_at"]) == row["updated_at"], "stale_feedback")
        base.update(feedback_id=row["id"], previous_update=row["updated_at"])
        if action == "revoke":
            return dict(base, action=action, outcome=row["outcome"], sub_reason=row["sub_reason"],
                        reason_redacted=field(data, "reason"))
    outcome = data.get("outcome")
    sub = data.get("sub_reason", "")
    require(outcome in OUTCOMES and (sub in REASONS if outcome == "not_applicable" else sub == ""),
            "invalid_outcome")
    require(base["knowledge_key"] or sub == "kb_missing", "source_required")
    if outcome == "ineffective":
        require(data.get("executed") is True and data.get("comparable") is True, "execution_unverified")
    return dict(base, action=action, outcome=outcome, sub_reason=sub,
                reason_redacted=field(data, "reason"))


def _proposal(row):
    return dict(proposal_id=row["proposal_id"], preview=json.loads(row["payload_json"]),
                payload_sha256=row["payload_sha256"], expires_at=row["expires_at"])


def propose(conn, data, actor="http"):
    key = request_key(data)
    with db.transaction(conn):
        old = conn.execute("SELECT * FROM pending_actions WHERE idempotency_key=?", (key,)).fetchone()
        if old:
            require(old["action_type"] == "feedback_kb" and old["actor_id"] == actor, "key_conflict")
            return _proposal(old)
        payload = pack(_payload(conn, data))
        pid = secrets.token_hex(16)
        expiry = (datetime.now(timezone.utc) + timedelta(hours=24)).isoformat()
        conn.execute("""INSERT INTO pending_actions(proposal_id,action_type,payload_json,payload_sha256,
                        actor_id,idempotency_key,expires_at,created_at) VALUES (?,'feedback_kb',?,?,?,?,?,?)""",
                     (pid, payload, digest(payload), actor, key, expiry, now()))
        return _proposal(conn.execute("SELECT * FROM pending_actions WHERE proposal_id=?", (pid,)).fetchone())


def approve(conn, pid, *, expected=None, request_id=None):
    """Maintainer only. Bind approval to the exact reviewed snapshot, including the prior revision."""
    with db.transaction(conn):
        row = conn.execute("""SELECT * FROM pending_actions WHERE proposal_id=?
                              AND action_type='feedback_kb'""", (pid,)).fetchone()
        require(row, "proposal_missing")
        key = row["idempotency_key"]
        require(request_id is None or request_id == key, "key_conflict")
        require(digest(row["payload_json"]) == row["payload_sha256"] and
                (expected is None or expected == row["payload_sha256"]), "proposal_changed")
        if row["status"] == "committed":
            return _receipt(conn, key)
        require(row["status"] == "pending" and row["expires_at"] > now(), "proposal_expired")
        result = _record(conn, json.loads(row["payload_json"]), key)
        conn.execute("UPDATE pending_actions SET status='committed', committed_at=? WHERE proposal_id=?",
                     (now(), pid))
        return result


def _receipt(conn, key):
    event = conn.execute("""SELECT feedback_id, action, outcome FROM knowledge_feedback_events
                            WHERE idempotency_key=?""", (key,)).fetchone()
    return dict(event) if event else None


def record(conn, data):
    """Trusted local CLI/UI only. External callers can only propose."""
    key = request_key(data)
    with db.transaction(conn):
        return _receipt(conn, key) or _record(conn, _payload(conn, data), key)


def _record(conn, item, key):
    keys = scope(item)
    ticket = item["ticket_id_hash"]
    action = item["action"]
    current = conn.execute(f"SELECT * FROM knowledge_feedback WHERE ticket_id_hash=? AND {SCOPE}",
                           (ticket, *keys)).fetchone()
    ts = now()
    fields = (item["outcome"], item["sub_reason"], item["reason_redacted"], "maintainer", key)
    if action == "create":
        if item["knowledge_key"]:
            source(conn, item, item["product"])
        require(not current, "already_recorded_use_amend")
        fid = conn.execute("""INSERT INTO knowledge_feedback(ticket_id_hash,knowledge_key,content_revision,
            product,version,component,outcome,sub_reason,reason_redacted,actor_id,idempotency_key,
            created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""", (ticket, *keys, *fields, ts, ts)).lastrowid
    else:
        fid = item["feedback_id"]
        require(current and current["id"] == fid and current["updated_at"] == item["previous_update"],
                "stale_feedback")
        require(action != "revoke" or not current["is_revoked"], "already_revoked")
        conn.execute("""UPDATE knowledge_feedback SET outcome=?,sub_reason=?,reason_redacted=?,
            actor_id=?, idempotency_key=?, is_revoked=?, updated_at=? WHERE id=?""",
                     (*fields, action == "revoke", ts, fid))
    conn.execute("""INSERT INTO knowledge_feedback_events(feedback_id,action,outcome,sub_reason,
        reason_redacted,actor_id,idempotency_key,created_at) VALUES(?,?,?,?,?,?,?,?)""", (fid, action, *fields, ts))
    if item["outcome"] == "wrong_or_outdated" and action != "revoke":
        conn.execute("""INSERT INTO knowledge_overrides(knowledge_key,content_revision,product,version,
            component,override_state,updated_at) VALUES(?,?,?,?,?,'pending_review',?)
            ON CONFLICT(knowledge_key,content_revision,product,version,component) DO UPDATE SET
            override_state='pending_review', updated_at=excluded.updated_at
            WHERE override_state!='disabled'""", (*keys, ts))
    elif current and current["outcome"] == "wrong_or_outdated":
        conn.execute(f"""DELETE FROM knowledge_overrides WHERE {SCOPE} AND override_state='pending_review'
            AND NOT EXISTS(SELECT 1 FROM knowledge_feedback WHERE {SCOPE}
            AND outcome='wrong_or_outdated' AND is_revoked=0)""", keys * 2)
    conn.execute("""UPDATE recent_ticket_refs SET review_status='marked',updated_at=?
                    WHERE ticket_id_hash=?""", (ts, ticket))
    if action != "revoke" and item["outcome"] == "partial":
        from src.drafts import create
        label = conn.execute("SELECT display_label FROM recent_ticket_refs WHERE ticket_id_hash=?",
                             (ticket,)).fetchone()
        create(conn, dict(item, idempotency_key="partial-" + key,
                          problem=(label and label[0]) or "待补充问题现象",
                          steps=item["reason_redacted"] or "待补充已验证的步骤和适用条件"))
    db.bump(conn, "feedback_version")
    return _receipt(conn, key)


def override(conn, override_id, state, allowed_versions=(), replacement_key="", note=""):
    require(state in ("disabled", "version_scoped"))
    require(isinstance(allowed_versions, (tuple, list)))
    allowed = sorted({version_name(v) for v in allowed_versions})
    require((bool(allowed) == (state == "version_scoped")) and "unknown" not in allowed, "invalid_allowlist")
    with db.transaction(conn):
        row = conn.execute("SELECT * FROM knowledge_overrides WHERE id=?", (override_id,)).fetchone()
        require(row and row["override_state"] == "pending_review", "review_missing")
        if replacement_key:
            source(conn, {"knowledge_key": replacement_key}, row["product"])
        # A whitelist covers the revision for this component across versions.
        version = "" if allowed else row["version"]
        if allowed:
            # Re-review of another version may supersede a previously approved whitelist.
            conn.execute("""DELETE FROM knowledge_overrides WHERE knowledge_key=? AND content_revision=?
                AND product=? AND version='' AND component=? AND override_state='version_scoped'""",
                (row["knowledge_key"], row["content_revision"], row["product"], row["component"]))
        conn.execute("""UPDATE knowledge_overrides SET override_state=?, version=?, allowed_versions_json=?,
                     replacement_key=?,approved_by='maintainer',note_redacted=?,updated_at=? WHERE id=?""",
                     (state, version, pack(allowed), replacement_key, clean(note), now(), override_id))
        db.bump(conn, "feedback_version")
    return {"override_status": state}


def save_ref(conn, data):
    """Record only known source identifiers. A retry cannot reopen a reviewed ticket."""
    key = request_key(data)
    tid = ticket_hash(data)
    sc = scenario(data)
    label = field(data, "display_label", 200)
    refs = data.get("cited_sources", [])
    require(isinstance(refs, list) and len(refs) <= 50)
    with db.transaction(conn):
        prior = conn.execute("SELECT * FROM pending_actions WHERE idempotency_key=?", (key,)).fetchone()
        if prior:
            require(prior["action_type"] == "ticket_ref", "key_conflict")
            saved = json.loads(prior["payload_json"])
            require(saved["ticket_id_hash"] == tid, "key_conflict")
            return {"ticket_ref": saved["ticket_ref"]}
        safe = []
        for ref in refs:
            require(isinstance(ref, dict) and ref.get("content_revision"))
            product = ref.get("product", sc["product"])
            require(product in ticket_filters(sc["product"])["product"], "invalid_product")
            fields = source(conn, ref, product)
            hit = ref.get("hit_status", "low")
            action = ref.get("action_taken", "review")
            require(hit in ("low", "no_match", "high") and action in ("cite", "review", "clarify"))
            safe.append(dict(fields, title_path=clean(ref.get("title_path", ""), 500),
                             hit_status=hit, action_taken=action))
        ts = now()
        row = conn.execute("""INSERT INTO recent_ticket_refs(ticket_id_hash,display_label,product,version,
            component,cited_sources_json,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)
            ON CONFLICT(ticket_id_hash) DO UPDATE SET display_label=excluded.display_label,
            product=excluded.product,version=excluded.version,component=excluded.component,
            cited_sources_json=excluded.cited_sources_json,updated_at=excluded.updated_at
            WHERE review_status='pending' RETURNING id""",
            (tid, label, sc["product"], sc["version"], sc["component"], pack(safe), ts, ts)).fetchone()
        if not row:
            row = conn.execute("SELECT id FROM recent_ticket_refs WHERE ticket_id_hash=?", (tid,)).fetchone()
        receipt = {"ticket_ref": row[0]}
        payload = pack(dict(receipt, ticket_id_hash=tid))
        conn.execute("""INSERT INTO pending_actions VALUES(?,'ticket_ref',?,?, 'http',?,
                        'committed',?,?,?)""", (secrets.token_hex(16), payload, digest(payload), key, ts, ts, ts))
        return receipt


def mark(conn, data):
    key = request_key(data)
    with db.transaction(conn):
        prior = _receipt(conn, key)
        if prior:
            return prior
        row = conn.execute("SELECT * FROM recent_ticket_refs WHERE id=?", (data.get("ref_id"),)).fetchone()
        require(row and row["review_status"] == "pending" and data.get("updated_at") == row["updated_at"],
                "stale_ticket")
        if data.get("outcome") == "ignore":
            conn.execute("UPDATE recent_ticket_refs SET review_status='ignored', updated_at=? WHERE id=?",
                         (now(), row["id"]))
            return {"ignored": True}
        refs = json.loads(row["cited_sources_json"])
        i = data.get("source_index")
        if not refs and data.get("sub_reason") == "kb_missing":
            ref = {"product": row["product"], "knowledge_key": "", "content_revision": ""}
        else:
            require(type(i) is int and 0 <= i < len(refs), "select_source")
            ref = refs[i]
        selected = dict(data, **ref, ticket_id_hash=row["ticket_id_hash"], action="create",
                        component=row["component"], version=row["version"])
        return _record(conn, _payload(conn, selected), key)
