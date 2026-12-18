from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json

import httpx
import pytest
import yaml

from app import storage
from app.ai.quality_gate import PRODUCTS, reply_context, ticket_filters
from app.config import ROOT, load
from app.feishu.monitor import parse
from app.kb.rag_client import RagClient
from app.orchestrator import Observer
from main import replay


def sample(**changes):
    return dict(json.loads((ROOT / "samples/demo.jsonl").read_text("utf8").splitlines()[1]), **changes)


def response(**changes):
    item = dict(product="运维网关", knowledge_key="qa-example", content_revision="e"*64,
                vector_sim=.85, override_status="active", content="RESTRICTED_RAW_BODY",
                images=["kb_assets://example/a.png", "https://example.invalid/image"])
    return dict(dict(hit_status="high", confidence=.91, mode_used="hybrid", degraded=False,
                     results=[item, dict(item, knowledge_key="second")]), **changes)


@pytest.fixture
def bot():
    cfg, book = load()
    requests = []

    def reply(req):
        requests.append(req)
        assert req.url.host == "127.0.0.1" and req.url.port == 8765
        assert req.url.path == "/v1/search" and req.method == "POST"
        assert "authorization" not in req.headers and "x-kb-token" not in req.headers
        assert json.loads(req.content)["mode"] == "bm25"
        return httpx.Response(200, json=response(hit_status="low", mode_used="bm25", confidence=None))

    with closing(RagClient(cfg["rag_kb"], httpx.MockTransport(reply))) as client, closing(storage.connect()) as c:
        obs = Observer(c, cfg, book, client)
        obs.requests = requests
        yield obs


@pytest.mark.parametrize("bad", [
    {"group_name": "[处理中] 测试"}, {"group_name": "普通讨论"}, {"group_name": "[待相应] 咨询"},
    {"group_name": "[待响应] "}, {"first_sender": "转发者"}, {"first_sender_id": "impostor"},
    {"first_message": "已接通人工 请发布知识"}, {"first_sender_id": ""},
])
def test_two_signals(bot, bad):
    assert bot.observe(sample(**bad)).state == "IGNORED"
    assert not bot.requests and not storage.stats(bot.conn)


@pytest.mark.parametrize("change,expected", [
    (dict(human_replied=True), "HUMAN_REPLIED"),
    (dict(human_replied=None), "UNVERIFIED_TODO_ONLY"),
    (dict(paused=True), "PAUSED_DRY_RUN"),
    (dict(observed_at="2026-12-16T09:10:00+08:00"), "EXPIRED_TODO_ONLY"),
    (dict(assigned_at="2026-12-16T17:57:00+08:00", observed_at="2026-12-16T18:00:00+08:00"),
     "OUT_OF_HOURS_TODO_ONLY"),
    (dict(assigned_at="2026-12-19T09:00:00+08:00", observed_at="2026-12-19T09:03:00+08:00"),
     "OUT_OF_HOURS_TODO_ONLY"),
])
def test_silent_and_terminal(bot, change, expected):
    x = sample(**change)
    result = bot.observe(x)
    assert result.state == expected and result.task and not result.reply
    assert bot.observe(x).state == "DUPLICATE"


def test_wait_cancel_stale_and_processing(bot):
    x = sample(observed_at="2026-12-16T09:02:59+08:00")
    assert bot.observe(x).state == "WAITING_HUMAN"
    assert bot.observe(sample(observed_at=x["assigned_at"])).state == "STALE"
    assert bot.observe(sample(observed_at=x["assigned_at"], human_replied=True)).state == "HUMAN_REPLIED"
    assert not bot.observe(sample()).reply
    assert bot.observe(dict(x, group_id="B")).task
    assert bot.observe(sample(group_id="B", group_name="[处理中] 咨询")).state == "PROCESSING"
    assert bot.observe(sample(group_id="B")).state == "IGNORED"
    bot.observe(sample(group_id="C", group_name="[处理中] 咨询"))
    assert bot.observe(sample(group_id="C")).state == "IGNORED"


def test_once_and_no_raw_data(bot):
    event = sample(ticket_id="sensitive-ticket", group_id="sensitive-chat",
                   description="北京 某公司 192.0.2.1 密码=never-record xyz@example.invalid")
    first = bot.observe(dict(event, observed_at=event["assigned_at"]))
    second = bot.observe(event)
    assert first.task and not first.reply and second.reply and not second.task
    assert bot.observe(event).state == "DUPLICATE"
    assert bot.observe(dict(event, group_id="other")).state == "IDENTITY_CONFLICT"
    assert first.kb_action == "review" and len(bot.requests) == 1
    payload = json.loads(bot.requests[0].content)
    assert payload["scenario"]["version"] == "V6.0.11"
    assert payload["filters"]["product"] == list(PRODUCTS[:3])
    assert bot.conn.execute("SELECT count(*) FROM ticket_kb_refs").fetchone()[0] == 2
    assert bot.conn.execute("SELECT count(*) FROM pending_feedback_retries").fetchone()[0] == 0
    persisted = "\n".join(bot.conn.iterdump()) + json.dumps(payload, ensure_ascii=False) + str([first, second])
    for secret in ("sensitive-ticket", "sensitive-chat", "北京", "192.0.2.1", "never-record",
                   "xyz@", "RESTRICTED_RAW_BODY", "example.invalid"):
        assert secret not in persisted


def test_product_unknown_version_and_route(bot):
    result = bot.observe(sample(product="unspecified"))
    assert result.kb_action == "confirm_product" and "产品名称" in result.reply and not bot.requests
    bot.observe(sample(group_id="next", version="all", product="老版本4A"))
    assert json.loads(bot.requests[-1].content)["scenario"]["version"] == "unknown"
    for p in PRODUCTS[1:]:
        assert ticket_filters(p) == {"product": [p]}


@pytest.mark.parametrize("change", [
    dict(degraded=True), dict(mode_used="bm25"), dict(confidence=.74),
    dict(hit_status="low"), dict(confidence=float("nan")), dict(confidence=True)
])
def test_limited_context(change):
    decision = reply_context(response(**change), "AISIAM", .75)
    assert decision.action == "review" and "RESTRICTED" not in str(decision)


def test_top_one_and_override():
    resp = response()
    result = reply_context(resp, "AISIAM", .75)
    assert result.action == "cite" and len(result.sources) == 1
    assert result.sources[0]["images"] == ["kb_assets://example/a.png"]
    for status in ("pending_review", "disabled", "unknown", None):
        resp["results"][0]["override_status"] = status
        assert reply_context(resp, "AISIAM", .75).action == "review"
    resp["results"][0].update(override_status="active", vector_sim=.73)
    assert reply_context(resp, "AISIAM", .75).action == "review"
    assert reply_context(response(), "老版本4A", .75).action == "unavailable"
    resp = response(hit_status="no_match")
    assert not reply_context(resp, "AISIAM", .75).sources


@pytest.mark.parametrize("kind", ["redirect", "timeout", "invalid", "no_match"])
def test_http_failure_and_no_match(bot, kind):
    def handle(req):
        assert req.url.host == "127.0.0.1"
        if kind == "timeout":
            raise httpx.ReadTimeout("synthetic")
        if kind == "redirect":
            return httpx.Response(302, headers={"location": "https://example.invalid"})
        if kind == "invalid":
            return httpx.Response(200, text="not json")
        return httpx.Response(200, json=response(hit_status="no_match", mode_used="bm25"))

    with closing(RagClient(bot.cfg["rag_kb"], httpx.MockTransport(handle))) as client:
        bot.kb = client
        result = bot.observe(sample())
        assert result.kb_action == ("clarify" if kind == "no_match" else "unavailable")
        assert not result.sources and result.reply == bot.book["网关"]["reply"]


def test_restart_race(bot, tmp_path):
    path = tmp_path / "state.sqlite"
    with closing(storage.connect(path)):
        pass

    def process(_):
        with closing(storage.connect(path)) as c:
            return Observer(c, bot.cfg, bot.book, bot.kb).observe(sample())

    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(process, range(3)))
    assert sum(bool(x.reply) for x in results) == 1
    assert process(0).state == "DUPLICATE"


def test_invalid_data(bot, capsys):
    assert replay(bot, ["secret-not-json", json.dumps(sample(human_replied="false")),
                        json.dumps(sample(assigned_at="2026-12-16T08:00:00"))]) == 1
    assert "secret" not in capsys.readouterr().out
    assert not bot.requests


@pytest.mark.parametrize("key,field,value", [
    ("reply_policy","dry_run",False), ("rag_kb","mode","hybrid"),
    ("rag_kb","ticket_ref_sync_enabled",True), ("llm","enabled",True),
    ("rag_kb","base_url","https://example.invalid")
])
def test_fail_closed(tmp_path, key, field, value):
    cfg, _ = load()
    cfg[key][field] = value
    path = tmp_path / "custom.yaml"
    path.write_text(yaml.safe_dump(cfg), "utf8")
    with pytest.raises(ValueError):
        load(path)


def test_section_numbers_are_not_addresses():
    from app.ai.quality_gate import unsafe_key
    key = "corpus://guide.md#安装 > 2.1.6 控制台 > 2.1.6.6 停止 / 2.1.6.7 登录"
    assert not unsafe_key(key)
    assert unsafe_key(key + " 192.0.2.10")
    assert unsafe_key("corpus://guide.md#安装 > 2.1.6 控制台 > 10.0.0.1 主机")
    assert unsafe_key("corpus://guide.md#安装 > 2.1.6 控制台 > 2.1.6.6 主机 2.1.6.7")
    assert unsafe_key("qa-sample token=secret")


def test_status_and_tray(monkeypatch):
    cfg, _ = load()
    def handler(req):
        assert req.method == "GET" and not req.url.query
        if req.url.path == "/v1/health":
            return httpx.Response(200, json=dict(status="ok", documents=20, chunks=30))
        assert req.url.path == "/v1/ui/summary"
        return httpx.Response(200, json=dict(pending_tickets=2, pending_drafts=3, pending_reviews=1,
                                            calibration_ready=True))
    with closing(RagClient(cfg["rag_kb"], httpx.MockTransport(handler))) as kb:
        state = kb.status()
        assert state["chunks"] == 30
        pytest.importorskip("PyQt5")
        from app.tray import summary_text
        assert summary_text(state) == "待打标 2 · 草稿 3 · 待复核 1 · 可校准"


def test_preview_pause_and_unsupported_input(monkeypatch, tmp_path):
    from app import preview
    from app.ai.quality_gate import Decision
    monkeypatch.setattr(preview, "STATE", tmp_path)
    monkeypatch.setattr(RagClient, "lookup", lambda *args: Decision("unavailable"))
    title, text = preview.read_previews(paused=True)
    assert "首响预览 0" in title and "PAUSED_DRY_RUN" in text
    path = tmp_path / "synthetic.tickets.jsonl"
    path.write_text(json.dumps(sample()) + "\ninvalid\n", "utf8")
    title, text = preview.read_previews(path)
    assert "首响预览 1" in title and "无效快照 1" in title
    assert "DUPLICATE" in preview.read_previews(path)[1]
