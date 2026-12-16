"""本机 JSONL 回放工具。没有登录、群聊监控、消息发送和待办写入入口。"""
import argparse
from contextlib import closing
from dataclasses import asdict
import json
from pathlib import Path
import re
import sqlite3

from pydantic import ValidationError
import yaml

from src import db
from ticket_bot.orchestrator import Observer, counts, init_state
from ticket_bot.policy import HERE, LOCAL, Snapshot, load_policy


STATES = {
    "WAITING_HUMAN": "等待人工回复", "PROCESSING": "转为处理中，已取消",
    "HUMAN_REPLIED": "本人已回复", "IGNORED": "未触发", "DUPLICATE": "重复快照",
    "PREVIEW_GUIDED": "首响预览", "PREVIEW_FALLBACK": "兜底预览",
    "OUT_OF_HOURS_TODO_ONLY": "非工作时段，仅保留待办",
}


def replay(observer, stream, *, demo=False):
    for index, line in enumerate(stream, 1):
        if not line.strip():
            continue
        try:
            event = Snapshot.model_validate_json(line)
        except ValidationError:
            raise ValueError(f"第 {index} 行快照格式错误，已停止回放") from None
        result = observer.observe(event)
        if demo:
            print(f"\n{index:02d}  {event.observed_at:%H:%M:%S}  "
                  f"{STATES.get(result.state, result.state)}  {result.module}")
            if result.task:
                print("待办预览  " + result.task)
            if result.reply:
                print(result.reply)
        else:
            print(json.dumps({"line": index, **{k: v for k, v in asdict(result).items() if v}},
                             ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--demo", action="store_true", help="用合成样例在内存中演示")
    mode.add_argument("--replay", type=Path, help="回放本地脱敏的工单快照 JSONL")
    mode.add_argument("--stats", action="store_true", help="显示本地回放统计")
    args = parser.parse_args()
    try:
        if not args.demo:
            LOCAL.mkdir(exist_ok=True)
        with closing(db.connect(":memory:" if args.demo else LOCAL / "state.sqlite")) as conn:
            if args.stats:
                init_state(conn)
            else:
                path = HERE / "demo.jsonl" if args.demo else args.replay
                config = LOCAL / "ticket_bot.local.yaml"
                policy, book = load_policy(config if not args.demo and config.exists() else None)
                observer = Observer(conn, policy, book)
                print("本地观察模式。只生成待办和首响预览，不发送飞书消息。")
                with path.open(encoding="utf-8-sig") as stream:
                    replay(observer, stream, demo=args.demo)
            totals = counts(conn)
            if args.demo:
                print(f"\n共识别 {sum(row['total'] for row in totals)} 个工单群，实际发送 0 条。")
            else:
                print(json.dumps({"statistics": totals}, ensure_ascii=False))
    except (OSError, UnicodeError, sqlite3.Error, re.error, yaml.YAMLError, ValidationError,
            AttributeError, TypeError):
        parser.error("本地配置、数据文件或状态库异常，请检查格式及权限")
    except ValueError as exc:
        parser.error(str(exc) if str(exc).startswith("第 ") else "输入校验失败")


if __name__ == "__main__":
    main()
