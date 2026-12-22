"""Synthetic, network-isolated Edge pages. Never use a real profile for tests."""
from contextlib import closing
from datetime import datetime
import hashlib
import json

import pytest
from playwright.sync_api import sync_playwright

from app import storage
from app.ai.quality_gate import Decision
from app.config import load
from app.scheduler import CHINA
from tools import dom_calibrator as dom
from tools.auto_preview import Workflow

NAME = "Demo Assistant"
URL = "https://example.feishu.cn/next/messenger"
TICKET = "[待响应] AISIAM 网关访问出现 502 secret-value"


def card(title=NAME, badge="智能体", attrs=""):
    return f"""<div class="a11y_feed_card_item" data-feed-active="false" {attrs}>
      <div class="a11y_feed_card_main"><div><div><div>
        <div>{title}</div><span class="ud__tag__content">{badge}</span>
      </div></div></div><div>not a title</div></div></div>"""


def row(mid, who, text):
    return f"""<div class="messageList-row-wrapper"><div class="messageItem-wrapper" data-id="{mid}">
      <div class="message-item message-is-p2p message-{who}">
        <div class="message-text">{text}</div></div></div></div>"""


def fixture_html(feed, title=NAME):
    return f"""<!doctype html><meta charset="utf-8">{feed}
      <div class="page-content-messenger-chat" hidden><div class="lark-chat-right">
      <section class="chatContainer p2pChat"><div class="chatContainer_contentWrapper">
        <div class="chatContainer__headerWrapper"><i class="chatWindow_leftContent-bot"></i>
          <span class="chatWindow_header_title">{title}</span></div>
        <div class="chatMainContent"><div class="chatMessages"><div class="messageList">
          {row(1, 'self', TICKET)}
        </div></div></div></div></section></div></div>
      <script>
      window.clickCount=0;
      document.addEventListener('click', e => {{
        window.clickCount++;
        document.querySelector('.page-content-messenger-chat').hidden=false;
      }});
      </script>"""


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as pw:
        edge = pw.chromium.launch(channel="msedge", headless=True, chromium_sandbox=True)
        try:
            yield edge
        finally:
            edge.close()


@pytest.fixture
def session(browser, tmp_path, monkeypatch):
    monkeypatch.setattr(dom, "PIN", hashlib.sha256(NAME.encode()).hexdigest())
    monkeypatch.setattr(dom, "ORIGIN_FILE", tmp_path / "allowed.txt")
    dom.ORIGIN_FILE.write_text("example.feishu.cn")
    monkeypatch.setattr(dom, "STATUS", tmp_path / "state.json")
    page = browser.new_page(offline=True, service_workers="block")
    page.route("**/*", lambda route: route.fulfill(status=200, content_type="text/html",
                                                  body=fixture_html(card())) if route.request.url == URL
               else route.abort())
    page.goto(URL)
    cfg, book = load()
    now = [datetime(2026, 12, 22, 10, tzinfo=CHINA).timestamp()]
    queries = []

    class KB:
        def lookup(self, event, query):
            queries.append((event.product, query))
            return Decision("review")

    with closing(storage.connect(":memory:")) as conn:
        flow = Workflow(conn, cfg, book, KB(), clock=lambda: now[0])
        yield flow, page, now, queries
    page.close()


def tick(flow, page, times=1):
    for _ in range(times):
        result = flow.read(page, NAME)
        assert "secret-value" not in json.dumps(result)
        state = flow.sample(result)
    return state


def start(flow, page):
    assert tick(flow, page) == "verified_feed"
    assert tick(flow, page) == "opening"
    assert tick(flow, page, 2) == "observing"
    assert flow.summary["tickets"] == 0
    assert flow.counts["baseline"] == 1


def append(page, mid, sender, text):
    page.locator(".messageList").evaluate(
        "(e, html) => e.insertAdjacentHTML('beforeend', html)", row(mid, sender, text))


@pytest.mark.parametrize("feed", [
    card("Other"), card(badge="群聊"), card(badge=""), card()+card(),
    card(attrs='data-chat-type="group"'), card(NAME+" extra"),
    card("Other").replace("not a title", NAME),
    '<div class="feed-shortcut-item">'+card()+'</div>',
])
def test_no_ambiguous_or_group_click(session, feed):
    flow, page, _, _ = session
    page.set_content(fixture_html(feed))
    tick(flow, page, 3)
    assert page.evaluate("window.clickCount") == flow.summary["opened"] == 0


def test_detect_to_preview_once(session):
    flow, page, now, queries = session
    start(flow, page)
    append(page, 2, "other", TICKET)
    tick(flow, page, 3)
    assert flow.summary["result"] == "WAITING_HUMAN"
    assert len(queries) == 1 and queries[0][0] == "AISIAM" and "网关" in queries[0][1]
    assert "secret-value" not in str(queries)
    now[0] += 179
    tick(flow, page)
    assert "reply" not in flow.summary
    now[0] += 1
    tick(flow, page, 4)
    assert flow.summary["result"] == "PREVIEW_ONLY" and flow.summary["reply"]
    assert flow.summary["tickets"] == flow.summary["previews"] == 1
    assert flow.summary["sent"] == flow.summary["remote_tasks"] == 0
    assert page.evaluate("window.clickCount") == 1
    dom.report("observing", flow)
    assert "secret-value" not in dom.STATUS.read_text()


@pytest.mark.parametrize("sender,body", [("self", TICKET), ("other", "[处理中]"), ("unknown","?")])
def test_human_or_status_change_suppresses_preview(session, sender, body):
    flow, page, now, _ = session
    start(flow, page)
    append(page, 2, "other", TICKET)
    tick(flow, page, 3)
    now[0] += 180
    append(page, 3, sender, body)
    tick(flow, page, 5)
    assert flow.summary["previews"] == 0
    assert flow.summary["tickets"] == 1 and flow.ticket is None


def test_stop_on_switch(session):
    flow, page, now, _ = session
    start(flow, page)
    append(page, 2, "other", TICKET)
    tick(flow, page, 3)
    page.locator(".chatWindow_header_title").evaluate("e=>e.textContent='other'")
    now[0] += 180
    assert tick(flow, page) == "scope_lost"
    assert flow.stopped and not flow.ticket and not flow.summary["previews"]


def test_recheck_before_click(session):
    flow, page, _, _ = session
    tick(flow, page)
    page.set_content(fixture_html(card(badge="群聊")))
    tick(flow, page, 3)
    assert page.evaluate("window.clickCount") == 0


def test_self_and_normal_messages_are_not_dispatch(session):
    flow, page, _, queries = session
    start(flow, page)
    append(page, 2, "self", TICKET)
    append(page, 3, "other", "normal")
    tick(flow, page, 3)
    assert flow.counts["new"] == 2 and flow.counts["self"] == 1
    assert flow.summary["tickets"] == 0 and not queries


def test_unidentified_message_pauses_early(session):
    flow, page, now, _ = session
    start(flow, page)
    append(page, 2, "other", TICKET)
    tick(flow, page, 3)
    append(page, 3, "unknown", "unknown sender")
    tick(flow, page, 3)
    assert flow.summary["result"] == "PAUSED_DRY_RUN"
    now[0] += 181
    tick(flow, page)
    assert flow.summary["previews"] == 0


def test_cancel_before_click_on_origin_change(session):
    flow, page, _, _ = session
    tick(flow, page)
    dom.ORIGIN_FILE.write_text("other.feishu.cn")
    tick(flow, page, 2)
    assert page.evaluate("window.clickCount") == 0


def test_no_historical_ticket_even_if_inbound(session):
    flow, page, _, queries = session
    page.set_content(fixture_html(card()).replace("message-self", "message-other"))
    start(flow, page)
    tick(flow, page, 4)
    assert not queries and flow.summary["previews"] == 0
