"""One isolated, operator-selected Feishu bot chat. No ticket processing or sending."""
import hashlib
import json
import os
import sys
import re
import time
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import Error, sync_playwright
from PyQt5.QtCore import QLockFile

from app.config import STATE, load

ENTRY = "https://feishu.cn/messages"
# Pin the approved test assistant without publishing its personal display name.
PIN = "dffd245d1c389e96442a862d431ab5e509cb4de9861c8f099c47ecfd64b31263"
PROBE_FILE = Path(__file__).with_name("dom_probe.js")
PROBE = PROBE_FILE.read_text("utf8")
STATUS = STATE / "dom-persistent.json"
PROFILE = STATE / "browser-profile"
ORIGIN_FILE = STATE / "calibration-origin.local.txt"
CHAT_PATHS = {"messages", "messenger", "chat"}
PUBLIC_PATHS = CHAT_PATHS | {"client", "im", "web", "desktop", "home", "suite", "index.html",
                            "login", "passport", "accounts", "sso", "auth", "page", "app", "feed"}
TENANT = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.feishu\.cn")


def checked_target(value):
    name = value.strip()
    if hashlib.sha256(name.encode()).hexdigest() != PIN:
        raise ValueError("仅允许预先指定的测试机器人")
    return name


def safe_location(url):
    """No raw URL in the report. Hide unknown path components, queries and fragments."""
    parts = urlsplit(url)
    host = parts.hostname or ""
    if parts.scheme != "https" or parts.netloc != host or not (
            host == "feishu.cn" or TENANT.fullmatch(host)):
        return {"domain": "other", "path": "/[redacted]"}
    segments = [s if s in PUBLIC_PATHS else "[redacted]"
                for s in parts.path.split("/") if s][:5]
    return {"domain": host, "path": "/" + "/".join(segments)}


def allowed(url):
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.netloc == "accounts.feishu.cn":
        return False
    direct = parts.path.strip("/").split("/")[0] in CHAT_PATHS
    try:
        tenant = ORIGIN_FILE.read_text("utf-8-sig").strip()
    except FileNotFoundError:
        return direct and parts.netloc in {"feishu.cn", "www.feishu.cn"}
    except (OSError, UnicodeError):
        return False
    if not TENANT.fullmatch(tenant) or parts.netloc != tenant:
        return False
    # Enterprise shell nests the messenger one level below its root.
    nested = re.fullmatch(r"/([a-zA-Z0-9_-]{1,48})/messenger/?", parts.path)
    return direct or bool(nested and nested[1].lower() not in
                          {"accounts", "login", "passport", "sso", "auth", "oauth", "admin"})


def open_edge(pw, *, offline=False):
    if STATE.resolve() != STATE or PROFILE.resolve() != PROFILE:
        raise ValueError("禁止重定向浏览器数据目录")
    return pw.chromium.launch_persistent_context(
        user_data_dir=str(PROFILE), channel="msedge", headless=offline,
        chromium_sandbox=True, accept_downloads=False, no_viewport=True,
        offline=offline, service_workers="block" if offline else "allow",
    )


class Observer:
    """Only count a confirmed suffix after a stable baseline. Gaps end the run."""

    def __init__(self):
        self.seen = set()
        self.anchor = None
        self.candidate = None
        self.pending = None
        self.appended = []
        self.streak = 0
        self.scope = None
        self.stopped = False
        self.location = None
        self.hints = []
        self.counts = dict(baseline=0, new=0, self=0, other=0, unknown=0)

    def read(self, page, name):
        return sample_page(page, name)

    def sample(self, data):
        self.appended = []
        if self.stopped:
            return "stopped"
        self.hints = data.get("hints", [])
        if data["state"] != "ready":
            self.candidate = None
            if self.anchor is not None:
                self.stopped = True
                return "scope_lost"
            return data["state"]
        rows = data["messages"]
        ids = [row["id"] for row in rows]
        scope = data["chat"]
        if self.anchor is None:
            signature = (scope, ids)
            if signature != self.candidate:
                self.candidate = signature
                return "stabilizing"
            self.scope = scope
            self.anchor = ids[-1] if ids else ""
            self.seen.update(ids)
            self.counts["baseline"] = len(ids)
            return "observing"
        if scope != self.scope or (self.anchor and self.anchor not in ids):
            self.stopped = True
            return "discontinuity"
        tail = rows[ids.index(self.anchor) + 1:] if self.anchor else rows
        if any(row["id"] in self.seen for row in tail):
            self.stopped = True
            return "reordered"
        # The web client can replace a local ID on acknowledgement. Keep the
        # last committed anchor until three consecutive polls agree on the tail.
        signature = tuple((row["id"], row["who"], row.get("ticket"), row.get("processing"))
                          for row in tail)
        if signature:
            self.streak = self.streak + 1 if self.pending == signature else 1
            self.pending = signature
            if self.streak < 3:
                return "settling"
        self.pending = None
        self.streak = 0
        self.appended = tail
        for row in tail:
            self.counts["new"] += 1
            self.counts[row["who"]] += 1
        self.seen.update(ids)
        self.anchor = ids[-1] if ids else ""
        return "observing"


def sample_page(page, name, probe=PROBE):
    url = page.url
    if urlsplit(url).netloc == "accounts.feishu.cn":
        return {"state": "waiting_scan"}
    if not allowed(url):
        return {"state": "waiting_login_or_origin"}
    return page.evaluate(probe, {"target": checked_target(name), "expected": url})


def report(state, observer):
    # Never persist IDs, arbitrary paths, query strings, fragments or exception messages.
    record = dict(dry_run=True, state=state, **observer.counts, updated=int(time.time()))
    if observer.location:
        record.update(observer.location)
    if observer.hints:
        record["selector_hints"] = observer.hints
    if hasattr(observer, "summary"):
        record["sandbox"] = observer.summary
    tmp = STATUS.with_suffix(".tmp")
    tmp.write_text(json.dumps(record, ensure_ascii=False), encoding="utf8")
    tmp.replace(STATUS)
    if sys.stdout:
        if "sandbox" in record:
            detail = record["sandbox"]
            print(f"仅预览 · {state}  历史 {record['baseline']}  新增 {record['new']}  "
                  f"本人 {record['self']}  模拟派单 {detail['tickets']}  首响预览 {detail['previews']}  "
                  f"发送 0  {detail.get('result', '')}", flush=True)
            if detail.get("reply") and state == "observing":
                print(f"回复预览  {detail['reply']}", flush=True)
        else:
            print(json.dumps(record), flush=True)


def observe(context, page, name, observer):
    """Stop DOM reads on a gap or timeout. Leave the operator's window open."""
    previous = None
    last = 0
    deadline = time.monotonic() + 1800
    while not page.is_closed():
        if (STATE / "dom-persistent.stop").is_file():
            report("paused", observer)
            return
        if observer.stopped:
            page.wait_for_timeout(1000)
            continue
        if time.monotonic() >= deadline:
            observer.stopped = True
            observer.sample({"state": "timeout"})
            report("timeout", observer)
            continue
        observer.location = safe_location(page.url)
        if len(context.pages) != 1:
            data = {"state": "multiple_tabs"}
        else:
            try:
                data = observer.read(page, name)
            except Error:
                data = {"state": "page_transition"}
        state = observer.sample(data)
        current = (state, observer.counts["new"], observer.location, observer.hints, getattr(observer, "revision", 0))
        if current != previous or time.monotonic() - last >= 15:
            report(state, observer)
            previous, last = current, time.monotonic()
        page.wait_for_timeout(1000)


def main(observer=None, target=None):
    load()  # rejects dry_run != true and external services before opening Edge
    name = checked_target(target or os.environ.pop("BOT_CALIBRATION_NAME", "") or
                          input("请输入指定测试机器人的完整显示名，按回车启动独立 Edge\n"))
    STATE.mkdir(exist_ok=True)
    lock = QLockFile(str(STATE / "dom-persistent.lock"))
    lock.setStaleLockTime(0)
    if not lock.tryLock(0):
        print("已有校准窗口运行")
        return 1
    observer = observer or Observer()
    report("starting", observer)
    try:
        with sync_playwright() as pw:
            context = open_edge(pw)
            try:
                if len(context.pages) > 1:
                    report("multiple_tabs", observer)
                    return 1
                page = context.pages[0] if context.pages else context.new_page()
                page.goto(ENTRY, wait_until="commit", timeout=45000)
                try:
                    observe(context, page, name, observer)
                except Error:
                    if not page.is_closed():
                        raise
                if page.is_closed() and not observer.stopped:
                    report("closed", observer)
            finally:
                context.close()
    except (Error, KeyboardInterrupt):
        report("closed_or_browser_error", observer)
        return 1
    finally:
        lock.unlock()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
