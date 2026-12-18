"""Replay a user-selected snapshot, keeping all Qt widgets on the GUI thread."""
from contextlib import closing
import json
from pathlib import Path

from app import storage
from app.config import ROOT, STATE, load
from app.kb.rag_client import RagClient
from app.orchestrator import Observer, Preview


def read_events(path=None, paused=False):
    custom = STATE / "config.local.yaml"
    cfg, book = load(custom if path and custom.is_file() else None)
    if path:
        STATE.mkdir(exist_ok=True)
    db = STATE / "state.sqlite" if path else ":memory:"
    events = []
    with closing(storage.connect(db)) as conn, closing(RagClient(cfg["rag_kb"])) as kb:
        bot = Observer(conn, cfg, book, kb)
        with Path(path or ROOT / "samples/demo.jsonl").open(encoding="utf-8-sig") as stream:
            for line in stream:
                try:
                    row = json.loads(line)
                    if paused and isinstance(row, dict):
                        row["paused"] = True
                    result = bot.observe(row)
                except (ValueError, TypeError, KeyError, OverflowError):
                    result = Preview("INVALID_SNAPSHOT")
                events.append(result)
    return events


def read_previews(path=None, paused=False):
    """Keep the plain-text consumer independent of Qt."""
    lines = []
    previews = tasks = invalid = 0
    for i, result in enumerate(read_events(path, paused), 1):
        if result.state == "INVALID_SNAPSHOT":
            invalid += 1
            lines.append(f"{i:02}   快照无效")
            continue
        title = f"{i:02}   {result.module}   {result.state}   {result.kb_action}"
        lines.append(title)
        if result.task:
            tasks += 1
            lines.append(f"待办预览    {result.task}    参考来源 {result.sources} 项")
        if result.reply:
            previews += 1
            lines.append(f"首响预览    {result.reply}")
        lines.append("")
    return (f"本地待办 {tasks}    首响预览 {previews}    无效快照 {invalid}    飞书发送 0",
            "\n".join(lines))
