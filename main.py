"""Local observation CLI. No Feishu credentials, writer token or LLM access."""
import argparse
from contextlib import closing
from datetime import datetime
import json
from pathlib import Path
import sqlite3
import sys

import httpx
import yaml

from app import storage
from app.config import ROOT, STATE, load
from app.kb.rag_client import RagClient
from app.orchestrator import Observer


def emit(data):
    print(json.dumps(data, ensure_ascii=False), flush=True)


def replay(observer, events, persistent=False):
    counts = dict(snapshots=0, tasks=0, previews=0, rejected=0, sent=0, remote_tasks=0)
    for i, item in enumerate(events, 1):
        counts["snapshots"] += 1
        try:
            result = observer.observe(json.loads(item))
        except (ValueError, TypeError, OverflowError, KeyError):
            emit(dict(line=i, state="INVALID_SNAPSHOT"))
            counts["rejected"] += 1
            continue
        counts["tasks"] += bool(result.task)
        counts["previews"] += bool(result.reply)
        emit(dict(line=i, **result.public()))
    emit(counts)
    if persistent:
        day = datetime.now().date().isoformat()
        with (STATE / (day + ".jsonl")).open("a", encoding="utf8") as f:
            f.write(json.dumps(counts) + "\n")
    return int(bool(counts["rejected"]))


def main():
    parser = argparse.ArgumentParser(description="工单观察模式 | 不发送消息，不创建远程任务")
    run = parser.add_mutually_exclusive_group(required=True)
    run.add_argument("--demo", action="store_true", help="合成快照演示，状态仅在内存中")
    run.add_argument("--replay", type=Path, help="回放已脱敏的 JSONL 文件")
    run.add_argument("--stats", action="store_true", help="仅显示本地回放统计")
    run.add_argument("--check", action="store_true", help="检查本机 KB 与待办摘要")
    run.add_argument("--edge-demo", action="store_true", help="本地合成派单页面回放")
    run.add_argument("--tray", action="store_true", help="观察模式托盘")
    args = parser.parse_args()
    local_config = STATE / "config.local.yaml"
    cfg, book = load(local_config if args.replay and local_config.is_file() else None)
    if args.tray:
        from app.tray import run_tray
        return run_tray(cfg)
    with closing(RagClient(cfg["rag_kb"])) as kb:
        if args.check:
            emit(dict(dry_run=True, **kb.status()))
            return 0
        persistent = args.replay or args.stats
        if persistent:
            STATE.mkdir(exist_ok=True)
        with closing(storage.connect(STATE / "state.sqlite" if persistent else ":memory:")) as conn:
            if args.stats:
                emit(storage.stats(conn))
                return 0
            observer = Observer(conn, cfg, book, kb)
            print("Dry-Run | 本地待办与首响预览 | 飞书发送关闭 | 本地 BM25")
            if args.edge_demo:
                from app.feishu.browser import demo
                return replay(observer, demo())
            with (args.replay or ROOT / "samples/demo.jsonl").open(encoding="utf-8-sig") as stream:
                return replay(observer, stream, bool(args.replay))


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, TypeError, KeyError, OSError, sqlite3.Error, yaml.YAMLError,
            ImportError, httpx.HTTPError, RuntimeError) as exc:
        print(f"观察工具停止 ({type(exc).__name__})，请检查配置、环境、样本和本机 KB。", file=sys.stderr)
        sys.exit(2)
