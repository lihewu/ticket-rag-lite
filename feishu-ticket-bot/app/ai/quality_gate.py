"""v2.2 bot_policy contract. Only safe provenance may enter an observation."""
from dataclasses import dataclass
import re

PRODUCTS = ("AISIAM", "运维网关", "通用中间件", "老版本4A", "AISCSA6.0")


def ticket_filters(product):
    if product not in PRODUCTS:
        raise ValueError("未知产品")
    return {"product": list(PRODUCTS[:3]) if product == "AISIAM" else [product]}


@dataclass(frozen=True)
class Decision:
    action: str
    sources: tuple = ()


def score(value):
    return value if type(value) in (float, int) and 0 <= value <= 1 else 0


def unsafe_key(key):
    # A heading like "2.1.6.6 启停" is allowed only below its own numbered parent.
    # Do not exempt arbitrary dotted numbers elsewhere in the title.
    path, _, title = key.partition("#")
    if path.startswith("corpus://") and path.endswith((".md", ".docx")) and title:
        parts = title.split(" > ")
        if len(parts) >= 2:
            parent = re.match(r"(2\.\d{1,2}\.\d{1,2})\s", parts[-2])
            if parent:
                parts[-1] = re.sub(r"(^| / )" + re.escape(parent[1]) + r"(?:\.\d{1,2})+(?=\s+[\u4e00-\u9fff])",
                                   " ", parts[-1])
                key = path + "#" + " > ".join(parts)
    return bool(re.search(r"(?:\d+\.){3}\d+|@|(?i:password|token|secret)\s*[:=]", key))


def applicability_block(first):
    """Same applicability judgement emitted by the KB API, independent of rerank switches.

    Legacy/offline responses without the applicability object keep the original threshold flow.
    Returns None (allowed/legacy), "clarify", or "review".
    """
    app = first.get("applicability") if isinstance(first, dict) else None
    if not isinstance(app, dict):
        return None
    if app.get("direct_citation_allowed") is True:
        return None
    action = app.get("block_action")
    if action in ("clarify", "review"):
        return action
    return "review" if app.get("relation") == "incompatible" else "clarify"


def reply_context(response, product, threshold):
    status = response["hit_status"]
    if status == "no_match":
        return Decision("clarify")
    rows = response["results"]
    if status not in ("low", "high") or not isinstance(rows, list) or not rows:
        return Decision("unavailable")
    allowed = ticket_filters(product)["product"]
    first = rows[0]
    # Product boundary is enforced before any applicability decision.
    if first.get("product") not in allowed:
        return Decision("unavailable")
    app = first.get("applicability") if isinstance(first, dict) else None
    if isinstance(app, dict) and app.get("relation") == "filter_conflict":
        return Decision("clarify")
    would_cite = (status == "high" and response.get("degraded") is False
                  and response.get("mode_used") in ("vector", "hybrid")
                  and score(response.get("confidence")) >= threshold
                  and score(first.get("vector_sim")) >= threshold
                  and first.get("override_status") in ("active", "version_scoped"))
    cite = would_cite
    if would_cite:
        blocked = applicability_block(first)
        if blocked == "clarify":
            return Decision("clarify")
        if blocked == "review":
            cite = False
    refs = []
    for row in rows[:1 if cite else 3]:
        key, rev = row["knowledge_key"], row["content_revision"]
        if (row["product"] not in allowed or not isinstance(key, str) or not key.strip()
                or not isinstance(rev, str) or not re.fullmatch("[0-9a-f]{64}", rev)):
            return Decision("unavailable")
        # Do not persist a chapter heading containing site addresses or tokens.
        if unsafe_key(key):
            if cite:
                return Decision("review")
            continue
        images = [p for p in row.get("images", []) if isinstance(p, str)
                  and p.startswith(("kb_assets://", "corpus://")) and ".." not in p
                  and not re.search(r"(?:\d+\.){3}\d+|@|[?#]", p)]
        refs.append(dict(product=row["product"], knowledge_key=key, content_revision=rev,
                         hit_status=status, action_taken="cite" if cite else "review", images=images))
    return Decision("cite" if cite else "review", tuple(refs))
