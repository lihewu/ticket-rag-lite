from dataclasses import asdict, dataclass

from app import storage
from app.ai.quality_gate import PRODUCTS
from app.ai.sanitizer import analyze
from app.feishu.monitor import parse
from app.scheduler import decide, local


@dataclass(frozen=True)
class Preview:
    state: str
    module: str = ""
    task: str = ""
    reply: str = ""
    kb_action: str = ""
    sources: int = 0

    def public(self):
        return {key: value for key, value in asdict(self).items() if value}


class Observer:
    def __init__(self, conn, cfg, book, kb):
        self.conn, self.cfg, self.book, self.kb = conn, cfg, book, kb

    def observe(self, row):
        event = parse(row, self.cfg["feishu"])
        if event is None:
            return Preview("IGNORED")
        conn = self.conn
        chat = storage.identity(conn, "chat", event.chat)
        ticket = storage.identity(conn, "ticket", event.ticket) if event.ticket else chat
        if event.processing:
            with storage.transaction(conn):
                conn.execute("INSERT OR IGNORE INTO handled_chats VALUES (?)", (chat,))
                changed = conn.execute("""UPDATE observations SET state='PROCESSING'
                    WHERE chat=? AND state='WAITING_HUMAN'""", (chat,))
            return Preview("PROCESSING" if changed.rowcount else "IGNORED")

        def handled():
            return conn.execute("SELECT 1 FROM handled_chats WHERE chat=?", (chat,)).fetchone()

        def previous():
            return conn.execute("SELECT * FROM observations WHERE chat=? OR ticket=?", (chat, ticket)).fetchone()

        if handled():
            return Preview("IGNORED")
        if previous() is None:
            module, query = analyze(event.subject, self.book)
            result = self.kb.lookup(event, query)
        # Never hold the SQLite writer lock during an HTTP request.
        with storage.transaction(conn):
            if handled():
                return Preview("IGNORED")
            old = previous()
            policy = self.cfg["reply_policy"]
            product = event.product if event.product in PRODUCTS else "unknown"
            if old:
                if (old["chat"], old["ticket"], old["assigned"]) != (chat, ticket, event.assigned):
                    return Preview("IDENTITY_CONFLICT")
                if old["state"] != "WAITING_HUMAN":
                    return Preview("DUPLICATE")
                if event.now < old["last_seen"] and event.human_replied is not True:
                    return Preview("STALE")
                if old["product"] != product and event.human_replied is not True:
                    return Preview("IDENTITY_CONFLICT")
                module, action, due = old["module"], old["kb_action"], old["due"]
            else:
                due, action = event.assigned + policy["delay_seconds"], result.action
            rule = self.book.get(module)
            hint = rule["reply"] if rule else policy["fallback_reply"]
            if action == "confirm_product":
                hint = "您好，已收到。请先确认产品名称、版本和出现问题的操作步骤，并提供脱敏报错。"
            if len(hint) > policy["max_reply_chars"]:
                hint = policy["fallback_reply"]
            state, reply = decide(event, policy, due, hint)
            if old:
                conn.execute("UPDATE observations SET state=?,last_seen=max(last_seen,?) WHERE chat=?",
                             (state, event.now, chat))
                return Preview(state, module, reply=reply, kb_action=action)
            conn.execute("INSERT INTO observations VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                         (chat, ticket, local(event.assigned).date().isoformat(), event.assigned,
                          due, event.now, state, product, event.version, event.component, module, action))
            storage.bind(conn, ticket, event, result.sources)
            summary = rule["summary"] if rule else "工单待核实，请确认产品版本、影响范围及复现条件。"
            return Preview(state, module, summary, reply, action, len(result.sources))
