"""Explicitly pinned, non-sending robot sandbox. Never opens ticket groups."""
from contextlib import closing
from datetime import datetime
from pathlib import Path
import time
from urllib.parse import urlsplit

from app import storage
from app.ai.quality_gate import PRODUCTS
from app.config import STATE, load
from app.kb.rag_client import RagClient
from app.orchestrator import Observer as Tickets
from app.scheduler import CHINA
from tools import dom_calibrator as dom

DISCOVER = Path(__file__).with_name("discover_bot.js").read_text("utf8")
TARGET_FILE = STATE / "calibration-target.local.txt"


class Workflow(dom.Observer):
    """One test bot, one active simulated ticket. The real dispatch parser is unchanged."""

    def __init__(self, conn, cfg, book, kb, clock=time.time):
        super().__init__()
        self.tickets = Tickets(conn, cfg, book, kb)
        self.clock = clock
        self.words = sorted({word for rule in book.values() for word in rule["keywords"]})
        self.selected = False
        self.verified = False
        self.ticket = None
        self.due = 0
        self.delay = cfg["reply_policy"]["delay_seconds"]
        self.revision = 0
        self.summary = dict(opened=0, tickets=0, previews=0, sent=0, remote_tasks=0)

    def read(self, page, name):
        name = dom.checked_target(name)
        url = page.url
        if not dom.allowed(url):
            self.verified = False
            return {"state": "waiting_login_or_origin"}
        if not dom.ORIGIN_FILE.is_file() or (
                dom.ORIGIN_FILE.read_text("utf-8-sig").strip() != urlsplit(url).netloc):
            return {"state": "unapproved_origin"}
        args = dict(target=name, expected=url)
        if not self.selected:
            state = page.evaluate(DISCOVER, dict(args, activate=self.verified))
            self.verified = state == "verified_feed"
            if state == "opening":
                self.selected = True
                self.summary["opened"] = 1
            return {"state": state}
        # Never re-click if the operator leaves this conversation.
        return page.evaluate(dom.PROBE, dict(args, after=self.anchor, products=PRODUCTS,
                                             words=self.words))

    def sample(self, data):
        state = super().sample(data)
        if self.stopped:
            self.ticket = None
            self.summary.pop("reply", None)
            self.summary["result"] = "PAUSED"
        if state != "observing":
            if not self.selected and state != "verified_feed":
                self.verified = False
            return state
        now = int(self.clock())
        for message in self.appended:
            if message["who"] == "self":
                self.finish(now, human=True)
            elif message["who"] != "other":
                self.finish(now, human=None)
            elif message.get("processing"):
                self.finish(now, processing=True)
            elif message.get("ticket"):
                self.finish(now, human=None)
                self.begin(message["ticket"], now)
        if self.ticket and now >= self.due:
            self.finish(now)
        return state

    def begin(self, signal, now):
        # Adapt the sandbox protocol to a *synthetic* dispatch, never a real group.
        words = [w for w in signal["keywords"] if w in self.words]
        product = signal["product"] if signal["product"] in PRODUCTS else "unknown"
        self.summary["tickets"] += 1
        self.summary.pop("reply", None)
        stamp = datetime.fromtimestamp(now, CHINA).isoformat()
        self.ticket = dict(group_id=f"simulation-{self.summary['tickets']}",
                           group_name="[待响应] " + (" ".join(words) or "问题待确认"),
                           first_sender="示例派单台", first_sender_id="demo-dispatch",
                           first_message="已接通人工服务", product=product,
                           assigned_at=stamp, observed_at=stamp, human_replied=False)
        self.due = now + self.delay
        result = self.tickets.observe(self.ticket)
        self.summary.update(result=result.state, module=result.module, sources=result.sources,
                            kb_action=result.kb_action)
        if result.state != "WAITING_HUMAN":
            self.ticket = None
        self.revision += 1

    def finish(self, now, human=False, processing=False):
        if not self.ticket:
            return
        event = self.ticket.copy()
        event.update(observed_at=datetime.fromtimestamp(now, CHINA).isoformat(), human_replied=human)
        if human is None:
            event["paused"] = True
        if processing:
            event["group_name"] = "[处理中]"
        result = self.tickets.observe(event)
        self.summary["result"] = result.state
        self.revision += 1
        if result.reply:
            self.summary["reply"] = result.reply
            self.summary["previews"] += 1
        self.ticket = None


def main():
    cfg, book = load()
    if not TARGET_FILE.is_file() or not dom.ORIGIN_FILE.is_file():
        print("缺少本机校准配置，已停止。请检查 .runtime 目录。")
        return 1
    target = dom.checked_target(TARGET_FILE.read_text("utf-8-sig"))
    with closing(storage.connect(":memory:")) as conn, closing(RagClient(cfg["rag_kb"])) as kb:
        return dom.main(Workflow(conn, cfg, book, kb), target)


if __name__ == "__main__":
    raise SystemExit(main())
