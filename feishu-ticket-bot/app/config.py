from pathlib import Path
from datetime import time
import re
import yaml

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / ".runtime"
BASE = "http://127.0.0.1:8765"


def load(path=None):
    cfg = yaml.safe_load((path or ROOT / "config.yaml").read_text("utf-8-sig"))
    kb, reply = cfg["rag_kb"], cfg["reply_policy"]
    if (reply["dry_run"] is not True or kb["ticket_ref_sync_enabled"] is not False
            or any(cfg[k]["enabled"] is not False for k in ("llm", "xiaoba", "readonly_db"))
            or kb["base_url"] != BASE or kb["mode"] != "bm25" or kb["t_high"] != .75
            or kb["search_timeout_sec"] != 5):
        raise ValueError("当前版本只允许本机只读观察模式")
    sch = reply["work_schedule"]
    if (not 0 < reply["delay_seconds"] < 600
            or not 0 < len(reply["fallback_reply"]) <= reply["max_reply_chars"] <= 180
            or time.fromisoformat(sch["start_time"]) >= time.fromisoformat(sch["end_time"])
            or not set(sch["weekdays"]) <= set(range(1, 8))):
        raise ValueError("检查时间和首响策略")
    source = cfg["feishu"]
    ids = source["dispatch_sender_ids"]
    if (not isinstance(ids, list) or not ids or not all(isinstance(i, str) and i.strip() for i in ids)
            or not source["dispatch_sender"] or re.fullmatch(source["dispatch_pattern"], "")
            or "subject" not in re.compile(source["group_pattern"]).groupindex):
        raise ValueError("检查群名及派单来源规则")
    book = yaml.safe_load((ROOT / "log_guidance_playbook.yaml").read_text("utf-8-sig"))
    for rule in book.values():
        if not (rule["keywords"] and all(isinstance(t, str) and t for t in rule["keywords"])
                and 0 < len(rule["reply"]) <= reply["max_reply_chars"] and 0 < len(rule["summary"]) <= 40):
            raise ValueError("检查引导手册")
    return cfg, book
