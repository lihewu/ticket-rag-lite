"""Strict normalization of operator-provided, already de-identified observations."""
from dataclasses import dataclass
import re

from app.scheduler import instant


@dataclass(frozen=True, repr=False)
class Snapshot:
    chat: str
    ticket: str
    assigned: int
    now: int
    human_replied: bool | None
    paused: bool
    product: str
    version: str
    component: str
    subject: str
    processing: bool


def parse(row, rules):
    if not isinstance(row, dict):
        raise ValueError("快照格式错误")

    def field(key, limit=256):
        value = row.get(key, "")
        if not isinstance(value, str) or len(value) > limit:
            raise ValueError("无效字段")
        return value.strip()

    chat, name = field("group_id"), field("group_name")
    if not chat or not name:
        raise ValueError("缺少群标识")
    processing = bool(re.match(rules["processing_pattern"], name))
    match = re.fullmatch(rules["group_pattern"], name)
    if not processing and not (match and match["subject"].strip()
            and field("first_sender") == rules["dispatch_sender"]
            and field("first_sender_id") in rules["dispatch_sender_ids"]
            and re.fullmatch(rules["dispatch_pattern"], field("first_message", 2048))):
        return None
    human, paused = row.get("human_replied"), row.get("paused", False)
    if (human is not None and type(human) is not bool) or type(paused) is not bool:
        raise ValueError("需要明确的布尔值")
    assigned, now = instant(field("assigned_at")), instant(field("observed_at"))
    if now < assigned:
        raise ValueError("时间顺序无效")
    version = field("version").upper()
    if not re.fullmatch(r"V?\d+(?:\.\d+){1,4}(?:[-+][A-Z0-9.-]{1,16})?", version):
        version = "unknown"
    component = field("component").lower()
    if not re.fullmatch(r"[a-z][a-z0-9._-]{0,47}", component):
        component = ""
    subject = "" if processing else match["subject"] + "\n" + field("description", 16000)
    return Snapshot(chat, field("ticket_id"), assigned, now, human, paused,
                    field("product"), version, component, subject, processing)
