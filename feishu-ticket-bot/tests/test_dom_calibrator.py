"""All page tests run against in-memory HTML with networking disabled."""
import json
import pytest
from playwright.sync_api import sync_playwright

from tools import dom_calibrator as dc

NAME = "Test Assistant"


@pytest.fixture(scope="module")
def pw():
    with sync_playwright() as engine:
        yield engine


@pytest.fixture(scope="module")
def edge(pw):
    browser = pw.chromium.launch(channel="msedge", headless=True, chromium_sandbox=True)
    try:
        page = browser.new_page(offline=True, service_workers="block")
        page.route("**/*", lambda route: route.abort())
        yield page
    finally:
        browser.close()


def probe(edge, html):
    edge.set_content(html)
    return edge.evaluate(dc.PROBE, {"target": NAME, "expected": edge.url})


def chat(rows, title=NAME, badge="机器人", chat_id="test"):
    icon = '<i class="chatWindow_leftContent-bot"></i>' if badge == "机器人" else ""
    return f"""
        <div class="page-content-messenger-chat"><div class="lark-chat-right">
        <section class="chatContainer p2pChat" data-chat-id="{chat_id}">
          <div class="hasSidebar"><div class="chatContainer_contentWrapper">
            <div class="chatContainer__headerWrapper">{icon}
              <span class="chatWindow_header_title">{title}</span>
            </div>
            <div class="chatMainContent"><div class="chatMessages">
              <div class="messageList">{rows}</div>
            </div></div>
          </div></div>
        </section></div></div>"""


def row(mid, markers="", body="Private body"):
    return (f'<div class="messageList-row-wrapper"><div class="messageItem-wrapper" data-id="{mid}">'
            f'<div class="message-item message-is-p2p {markers}">{body}</div></div></div>')


def test_pin():
    with pytest.raises(ValueError):
        dc.checked_target(NAME)


@pytest.mark.parametrize("url", [
    "https://feishu.cn.attacker.invalid/messages", "https://accounts.feishu.cn/messages",
    "https://feishu.cn/login", "http://feishu.cn/messages", "https://feishu.cn@invalid/chat",
    "https://feishu.cn:8443/chat", "https://feishu.cn/messagesevil"
])
def test_origin(url, tmp_path, monkeypatch):
    monkeypatch.setattr(dc, "ORIGIN_FILE", tmp_path / "no-authorization")
    assert not dc.allowed(url)
    assert dc.allowed(dc.ENTRY)


@pytest.mark.parametrize("html", [
    chat(row(1), title="Other") + "<aside>"+chat(row(2))+"</aside>",
    chat(row(1), badge="群聊"), chat(row(1), title=NAME+" backup"),
    chat(row(1), badge=""), chat(row(1)) + chat(row(2)),
    chat(row(1) + row(1)), chat(row("")), chat(row("bad id")),
    chat(row(1)).replace("p2pChat", "groupChat"),
    chat(row(1)).replace("p2pChat", 'p2pChat" data-is-group="true'),
    chat(row(1)).replace("chatWindow_header_title", "fake-title"),
    chat('<blockquote>'+row(1)+'</blockquote>'),
    chat('<div hidden>'+row(3)+'</div>'),
    '<div role="dialog">'+chat(row(1))+'</div>',
])
def test_unverified_panes_are_ignored(edge, html):
    data = probe(edge, html)
    assert data["state"] != "ready"
    assert "messages" not in data


def test_baseline_new_and_self(edge, tmp_path, monkeypatch):
    obs = dc.Observer()
    first = row("private-01")
    data = probe(edge, chat(first))
    assert obs.sample(data) == "stabilizing"
    assert obs.sample(data) == "observing"
    rows = row("history") + first + row(2, "message-self") + row(3, "message-other")
    rows += row(4, body='<blockquote><div class="message-item message-is-p2p message-self">quote</div></blockquote>')
    rows += row(5, "message-other message-self")
    data = probe(edge, chat(rows))
    assert "Private body" not in str(data)
    assert obs.sample(data) == obs.sample(data) == "settling"
    assert obs.sample(data) == obs.sample(data) == "observing"
    assert obs.counts == {"baseline":1, "new":4, "self":1, "other":1, "unknown":2}
    path = tmp_path / "status.json"
    monkeypatch.setattr(dc, "STATUS", path)
    dc.report("observing", obs)
    saved = json.loads(path.read_text())
    assert set(saved) == set(obs.counts) | {"state","dry_run","updated","selector_hints"}
    assert "row_self" in saved["selector_hints"]
    assert "Private body" not in path.read_text()
    assert "private-01" not in path.read_text()


@pytest.mark.parametrize("after", [
    chat(row("new")), chat(row(1), title="Other"), chat(row(1), chat_id="replacement"),
    chat(row(2)+row(1)), chat(row(1), badge="群设置")
])
def test_gap_switch_or_reorder_stops(edge, after):
    obs = dc.Observer()
    start = probe(edge, chat(row(1)+row(2)))
    obs.sample(start)
    obs.sample(start)
    obs.sample(probe(edge, after))
    assert obs.stopped
    assert obs.sample(start) == "stopped"
    assert obs.counts["new"] == 0


def test_no_assumption_about_empty_chat(edge):
    assert probe(edge, chat("<div>empty</div>"))["state"] != "ready"


def test_acknowledgement_replaces_local_message_id(edge):
    obs = dc.Observer()
    initial = row(1, "message-self")
    baseline = probe(edge, chat(initial))
    obs.sample(baseline)
    obs.sample(baseline)
    local = probe(edge, chat(initial + row("pending", "message-self")))
    saved = probe(edge, chat(initial + row("final", "message-self message-me-read")))
    assert obs.sample(local) == obs.sample(local) == "settling"
    assert obs.sample(saved) == obs.sample(saved) == "settling"
    assert obs.counts["new"] == 0
    assert obs.sample(saved) == obs.sample(saved) == "observing"
    assert obs.counts["new"] == obs.counts["self"] == 1


def test_pause_keeps_edge_open_without_polling_other_chat(edge, monkeypatch, tmp_path):
    monkeypatch.setattr(dc, "STATE", tmp_path)
    monkeypatch.setattr(dc, "STATUS", tmp_path / "state.json")
    base = probe(edge, chat(row(1)))
    changed = probe(edge, chat(row(2)))
    samples = iter([base, base, changed])
    monkeypatch.setattr(dc, "sample_page", lambda *_: next(samples))
    waits = []

    def tick(_):
        waits.append(1)
        if len(waits) == 5:
            (tmp_path / "dom-persistent.stop").touch()
        assert len(waits) <= 5

    monkeypatch.setattr(edge, "wait_for_timeout", tick)
    obs = dc.Observer()
    dc.observe(edge.context, edge, NAME, obs)
    assert obs.stopped and not edge.is_closed() and len(waits) == 5
    assert obs.counts["new"] == 0


def test_never_probe_login_or_other_domains():
    class Page:
        url = "https://accounts.feishu.cn/login"

        def evaluate(self, *_):
            pytest.fail("Unexpected page access")

    page = Page()
    assert dc.sample_page(page, NAME)["state"] == "waiting_scan"
    page.url = "https://not-approved.invalid/messages"
    assert dc.sample_page(page, NAME)["state"] == "waiting_login_or_origin"


def test_safe_diagnostics(tmp_path, monkeypatch):
    obs = dc.Observer()
    monkeypatch.setattr(dc, "STATUS", tmp_path / "status.json")
    obs.location = dc.safe_location("https://example.feishu.cn/messages/chat/12345?a=secret#secret")
    dc.report("waiting_login_or_origin", obs)
    status = json.loads(dc.STATUS.read_text())
    assert status["domain"] == "example.feishu.cn"
    assert status["path"] == "/messages/chat/[redacted]"
    assert "secret" not in dc.STATUS.read_text()
    assert dc.safe_location("https://feishu.cn/client/abc%2F123")["path"] == "/client/[redacted]"
    assert dc.safe_location("https://attacker.invalid/chat")["domain"] == "other"
    assert dc.safe_location("https://user:pass@feishu.cn/messages")["domain"] == "other"


def test_exact_tenant_only_after_opt_in(tmp_path, monkeypatch):
    monkeypatch.setattr(dc, "ORIGIN_FILE", tmp_path / "approved.txt")
    tenant = "example.feishu.cn"
    url = "https://" + tenant + "/messages"
    assert not dc.allowed(url)
    dc.ORIGIN_FILE.write_text(tenant)
    assert dc.allowed(url)
    assert not dc.allowed("https://other.feishu.cn/messages")
    assert not dc.allowed("https://example.feishu.cn/accounts")
    for invalid in ("accounts.feishu.cn", "*.feishu.cn", "evil.invalid"):
        dc.ORIGIN_FILE.write_text(invalid)
        assert not dc.allowed("https://" + invalid + "/messages")


def test_edge_persistent_restart_offline(tmp_path, monkeypatch, pw):
    monkeypatch.setattr(dc, "STATE", tmp_path.resolve())
    monkeypatch.setattr(dc, "PROFILE", tmp_path.resolve() / "test-profile")
    address = "https://test.invalid/messages"
    for run in range(2):
        context = dc.open_edge(pw, offline=True)
        try:
            context.route("**/*", lambda route: route.fulfill(
                status=200, content_type="text/html", body="<p>Offline only</p>"))
            page = context.pages[0] if context.pages else context.new_page()
            page.goto(address)
            if not run:
                page.evaluate("localStorage.setItem('synthetic','saved')")
            else:
                assert page.evaluate("localStorage.getItem('synthetic')") == "saved"
        finally:
            context.close()


@pytest.mark.parametrize("prefix", ["next", "workspace", "v2", "web-client"])
def test_enterprise_route_is_tenant_only(tmp_path, monkeypatch, prefix):
    monkeypatch.setattr(dc, "ORIGIN_FILE", tmp_path / "approved.txt")
    origin = "https://example.feishu.cn"
    path = f"/{prefix}/messenger"
    assert not dc.allowed(origin + path)
    dc.ORIGIN_FILE.write_text("example.feishu.cn")
    assert dc.allowed(origin + path + "?x=1#view")
    assert dc.allowed(origin + path + "/")
    assert not dc.allowed("https://other.feishu.cn" + path)
    assert not dc.allowed("https://feishu.cn/messages")
    for bad in ("/login/messenger", "/foo/bar/messenger", "/account%2Fx/messenger",
                "/web/messenger-extra", "/auth/messenger", "/user/settings"):
        assert not dc.allowed(origin + bad)
