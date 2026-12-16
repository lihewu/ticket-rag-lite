from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import date, timedelta
import io
import json
from threading import Barrier

import pytest
from pydantic import ValidationError

from src import db
from src.bot_policy import reply_context
from ticket_bot import knowledge
from ticket_bot.__main__ import replay
from ticket_bot.orchestrator import Observer, counts
from ticket_bot.policy import HERE, Policy, Snapshot, load_policy


def event(seconds=0, **fields):
    first = Snapshot.model_validate_json((HERE / "demo.jsonl").read_text("utf8").splitlines()[0])
    return first.model_copy(update={"observed_at": first.assigned_at + timedelta(seconds=seconds), **fields})


def observer(conn, review=lambda product, query: "review"):
    return Observer(conn, *load_policy(), review=review)


@pytest.fixture
def bot():
    with closing(db.connect(":memory:")) as conn:
        yield observer(conn)


@pytest.mark.parametrize("change", [
    {"group_name": "[处理中] 示例"}, {"group_name": "[待响应] "},
    {"group_name": "其他群 [待响应] 示例"}, {"group_name": "[待相应] 示例"},
    {"first_sender": "普通用户"}, {"first_message": "转发 已接通人工"},
    {"first_message": ""}, {"group_name": "[已关闭] 示例"},
])
def test_two_signals_required(bot, change):
    assert bot.observe(event(**change)).state == "IGNORED"
    assert not counts(bot.conn)


def test_sender_and_policy_validation(bot):
    bot.policy.dispatch_sender_ids = ["example-bot"]
    assert bot.observe(event()).state == "IGNORED"
    assert bot.observe(event(first_sender_id="example-bot")).task
    for fields in ({"dry_run": False}, {"delay_seconds": 600}, {"group_pattern": ".*"},
                   {"days_off": ["2026-12-16"], "extra_workdays": ["2026-12-16"]}):
        with pytest.raises(ValidationError):
            Policy.model_validate({**bot.policy.model_dump(), **fields})


def test_wait_and_deduplicate(bot):
    assert bot.observe(event()).task
    assert bot.observe(event(179)).state == "WAITING_HUMAN"
    assert bot.observe(event(10)).state == "STALE"
    result = bot.observe(event(180))
    assert result.reply and not result.task and result.module == "网关"
    assert bot.observe(event(181)).state == "DUPLICATE"
    assert counts(bot.conn)[0]["total"] == 1


@pytest.mark.parametrize("seconds,change,state", [
    (180, {"human_replied": True}, "HUMAN_REPLIED"),
    (180, {"human_replied": None}, "UNVERIFIED_TODO_ONLY"),
    (180, {"group_name": "[处理中] 已接手", "first_message": ""}, "PROCESSING"),
    (179, {"paused": True}, "PAUSED_TODO_ONLY"),
    (600, {}, "EXPIRED_TODO_ONLY"),
])
def test_silent_state_survives_replay(bot, seconds, change, state):
    bot.observe(event())
    preview = bot.observe(event(seconds, **change))
    assert preview.state == state and not preview.reply
    assert not bot.observe(event(601)).reply


def test_out_of_hours_and_calendar(bot):
    for name, delta in (("night", timedelta(hours=9)), ("weekend", timedelta(days=3)),
                        ("boundary", timedelta(hours=8, minutes=58))):
        start = event().assigned_at + delta
        result = bot.observe(event(group_id=name, assigned_at=start,
                                   observed_at=start + timedelta(minutes=3)))
        assert result.task and not result.reply and result.state == "OUT_OF_HOURS_TODO_ONLY"
    bot.policy.days_off.add(date(2026, 12, 16))
    bot.policy.extra_workdays.add(date(2026, 12, 19))
    assert not bot.policy.working(event().assigned_at)
    assert bot.policy.working(event().assigned_at + timedelta(days=3))


def test_unknown_or_overlong_uses_fixed_fallback(bot):
    assert bot.observe(event(180, group_name="[待响应] (咨询)")).reply == bot.policy.fallback
    bot.policy.max_reply_chars = len(bot.policy.fallback)
    assert bot.observe(event(180, group_id="short")).reply == bot.policy.fallback


def test_replay_validates_time_and_human_status_without_echo(bot, capsys):
    for key, val in [("observed_at", "2026-12-16T10:00:00"), ("human_replied", "false"),
                     ("observed_at", "2026-12-15T09:00:00+08:00")]:
        data = event().model_dump(mode="json")
        data.update({key: val, "description": "private-marker"})
        with pytest.raises(ValueError, match="第 1 行") as err:
            replay(bot, io.StringIO(json.dumps(data)))
        assert "private-marker" not in str(err.value) + capsys.readouterr().out
    assert not counts(bot.conn)


def test_restart_and_no_plaintext(tmp_path):
    path = tmp_path / "bot.sqlite"
    sent = []
    details = dict(ticket_id="synthetic-issue", group_id="synthetic-room",
                   description="user=hidden_user password=hidden_password 192.0.2.9 私有描述")
    with closing(db.connect(path)) as conn:
        bot = observer(conn, lambda product, query: sent.append(query) or "review")
        assert bot.observe(event(**details)).task
        assert bot.observe(event(ticket_id="another", group_id="synthetic-room")).state == "IDENTITY_CONFLICT"
        assert bot.observe(event(group_id="new", ticket_id="synthetic-issue")).state == "IDENTITY_CONFLICT"
    with closing(db.connect(path)) as conn:
        preview = observer(conn).observe(event(180, **details))
        assert preview.reply and not preview.task
        local = str(preview) + str(list(conn.execute("SELECT * FROM observations").fetchone()))
        assert all(item not in local for item in ("synthetic-room", "synthetic-issue", "私有描述"))
    assert len(sent) == 1
    for secret in ("hidden_user", "hidden_password", "192.0.2.9"):
        assert secret not in sent[0] + local


def test_concurrent_snapshot_only_once(tmp_path):
    path = tmp_path / "race.sqlite"
    with closing(db.connect(path)) as conn:
        observer(conn)
    barrier = Barrier(2)

    def attempt():
        with closing(db.connect(path)) as conn:
            bot = observer(conn)
            barrier.wait(timeout=10)
            return bot.observe(event(180))

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: attempt(), range(2)))
    assert sum(bool(r.reply) for r in results) == sum(bool(r.task) for r in results) == 1


def test_local_only_lookup(tmp_path, monkeypatch):
    monkeypatch.setattr(knowledge, "DB_PATH", tmp_path / "missing.sqlite")
    assert knowledge.review_action("other", "hello") == "confirm_product"
    assert knowledge.review_action("AISIAM", "hello") == "unavailable"
    with pytest.raises(knowledge.EmbeddingUnavailable):
        knowledge.LocalEmbedder().request(["demo"])


@pytest.mark.parametrize("status", ["disabled", "pending_review"])
def test_block_unapproved_knowledge(status):
    response = dict(hit_status="high", degraded=False, mode_used="hybrid", confidence=0.93,
                    results=[dict(vector_sim=0.93, override_status=status, content="must not leak")])
    assert reply_context(response)["sources"] == []


def test_processing_seen_first_blocks_late_pending(bot):
    assert not bot.observe(event(240, group_name="[处理中] 示例")).reply
    assert not bot.observe(event(181)).reply
    assert not counts(bot.conn)


def test_subject_without_ticket_number_and_optional_mention(bot):
    preview = bot.observe(event(180, group_name="[待响应](系统资源界面显示问题)",
                                first_message="已接通人工服务"))
    assert preview.module == "系统资源"
    assert preview.task and preview.reply
    assert "界面显示问题" not in str(preview)
