"""工单观察状态机。所有输出为内存中的预览，事务中不执行外部操作。"""
from dataclasses import dataclass
from datetime import datetime, timedelta
import hmac
import re
import secrets

from src import db
from src.business_sanitizer import redact
from ticket_bot.knowledge import review_action
from ticket_bot.policy import CHINA, SLA, Snapshot


@dataclass(frozen=True)
class Preview:
    state: str
    module: str = ""
    task: str = ""
    reply: str = ""
    kb_action: str = ""


def init_state(conn):
    with db.transaction(conn):
        conn.execute("CREATE TABLE IF NOT EXISTS identity_key (id INTEGER PRIMARY KEY, value BLOB)")
        conn.execute("INSERT OR IGNORE INTO identity_key VALUES (1,?)", (secrets.token_bytes(32),))
        conn.execute("CREATE TABLE IF NOT EXISTS handled_chats (chat TEXT PRIMARY KEY)")
        conn.execute("""CREATE TABLE IF NOT EXISTS observations (
            chat TEXT PRIMARY KEY, ticket TEXT NOT NULL UNIQUE,
            assigned TEXT NOT NULL, last_seen TEXT NOT NULL, due TEXT NOT NULL,
            state TEXT NOT NULL, module TEXT NOT NULL, kb_action TEXT NOT NULL)""")


def counts(conn):
    return [dict(row) for row in conn.execute("""
        SELECT substr(assigned,1,10) AS day, module, state, count(*) AS total
        FROM observations GROUP BY day,module,state ORDER BY day,module,state""")]


class Observer:
    def __init__(self, conn, policy, book, *, review=review_action):
        self.conn = conn
        self.policy = policy
        self.book = book
        self.review = review
        init_state(conn)
        self.key = conn.execute("SELECT value FROM identity_key WHERE id=1").fetchone()[0]

    def _key(self, kind, value):
        return hmac.digest(self.key, (kind + ":" + value).encode(), "sha256").hex()

    def _decision(self, event, due, guidance):
        if event.human_replied is True:
            return "HUMAN_REPLIED", ""
        if event.paused:
            return "PAUSED_TODO_ONLY", ""
        if not all(self.policy.working(t) for t in (event.assigned_at, event.observed_at, due)):
            return "OUT_OF_HOURS_TODO_ONLY", ""
        if event.observed_at >= event.assigned_at + SLA:
            return "EXPIRED_TODO_ONLY", ""
        if event.observed_at < due:
            return "WAITING_HUMAN", ""
        if event.human_replied is not False:
            return "UNVERIFIED_TODO_ONLY", ""
        if guidance and len(guidance.reply) <= self.policy.max_reply_chars:
            return "PREVIEW_GUIDED", guidance.reply
        return "PREVIEW_FALLBACK", self.policy.fallback

    def observe(self, event: Snapshot):
        chat = self._key("chat", event.group_id)
        if re.match(self.policy.processing_pattern, event.group_name):
            with db.transaction(self.conn):
                # 乱序输入可能先出现处理中，旧待响应快照不得再次触发。
                self.conn.execute("INSERT OR IGNORE INTO handled_chats VALUES (?)", (chat,))
                updated = self.conn.execute(
                    "UPDATE observations SET state='PROCESSING' WHERE chat=? AND state='WAITING_HUMAN'",
                    (chat,))
                return Preview("PROCESSING" if updated.rowcount else "IGNORED")
        if not self.policy.matches(event):
            return Preview("IGNORED")
        ticket = self._key("ticket", event.ticket_id) if event.ticket_id else chat
        assigned = event.assigned_at.astimezone(CHINA).isoformat()
        now = event.observed_at.astimezone(CHINA).isoformat()
        prior = self.conn.execute(
            "SELECT 1 FROM observations WHERE chat=? OR ticket=?", (chat, ticket)).fetchone()
        module, action = "", ""
        if not prior:
            subject = re.fullmatch(self.policy.group_pattern, event.group_name)["subject"]
            text = redact(subject + "\n" + event.description).strip()
            module = next((name for name, rule in self.book.items()
                           if any(k and k.casefold() in text.casefold() for k in rule.keywords)), "其他咨询")
            action = self.review(event.product, text)

        # 首次分析结束后抢占唯一记录。重启、并发回放及重复快照共用这道锁。
        with db.transaction(self.conn):
            if self.conn.execute("SELECT 1 FROM handled_chats WHERE chat=?", (chat,)).fetchone():
                return Preview("IGNORED")
            row = self.conn.execute("SELECT * FROM observations WHERE chat=? OR ticket=?",
                                    (chat, ticket)).fetchone()
            task = ""
            if row:
                if (row["chat"], row["ticket"], row["assigned"]) != (chat, ticket, assigned):
                    return Preview("IDENTITY_CONFLICT")
                if row["state"] != "WAITING_HUMAN":
                    return Preview("DUPLICATE")
                # 晚到的人工发言证据仍可取消等待，旧的未回复快照不能回滚状态。
                if now < row["last_seen"] and event.human_replied is not True:
                    return Preview("STALE")
                module, action = row["module"], row["kb_action"]
                due = datetime.fromisoformat(row["due"])
            else:
                if not module:
                    return Preview("IDENTITY_CONFLICT")
                due = event.assigned_at.astimezone(CHINA) + timedelta(seconds=self.policy.delay_seconds)
                task = self.book[module].summary if module in self.book else "工单待核实，请确认产品版本、影响范围及复现条件。"

            state, reply = self._decision(event, due, self.book.get(module))
            self.conn.execute("""INSERT INTO observations
                (chat,ticket,assigned,last_seen,due,state,module,kb_action) VALUES (?,?,?,?,?,?,?,?)
                ON CONFLICT(chat) DO UPDATE SET state=excluded.state,
                    last_seen=max(observations.last_seen,excluded.last_seen)""",
                (chat, ticket, assigned, now, due.isoformat(), state, module, action))
            return Preview(state, module, task, reply, action)
