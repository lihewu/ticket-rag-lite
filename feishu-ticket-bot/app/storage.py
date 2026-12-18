"""Single-writer observation state. No message bodies or customer identifiers."""
from contextlib import contextmanager
import hmac
import json
import secrets
import sqlite3


def connect(path=":memory:"):
    conn = sqlite3.connect(path, isolation_level=None)
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS local_key(id INTEGER PRIMARY KEY, value BLOB NOT NULL);
        CREATE TABLE IF NOT EXISTS handled_chats(chat TEXT PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS observations(
            chat TEXT PRIMARY KEY, ticket TEXT UNIQUE NOT NULL, day TEXT NOT NULL,
            assigned INTEGER, due INTEGER, last_seen INTEGER, state TEXT NOT NULL,
            product TEXT NOT NULL, version TEXT, component TEXT, module TEXT, kb_action TEXT);
        CREATE TABLE IF NOT EXISTS ticket_kb_refs(
            ticket_id_hash TEXT NOT NULL REFERENCES observations(ticket),
            knowledge_key TEXT NOT NULL, content_revision TEXT NOT NULL,
            product TEXT, version TEXT, component TEXT, hit_status TEXT, action_taken TEXT,
            images_json TEXT, PRIMARY KEY(ticket_id_hash,knowledge_key,content_revision));
        CREATE TABLE IF NOT EXISTS pending_feedback_retries(
            idempotency_key TEXT PRIMARY KEY, payload_json TEXT NOT NULL,
            attempts INTEGER DEFAULT 0, retry_after INTEGER, error_category TEXT);
    """)
    conn.execute("INSERT OR IGNORE INTO local_key VALUES (1,?)", (secrets.token_bytes(32),))
    return conn


@contextmanager
def transaction(conn):
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
        conn.commit()
    except BaseException:
        conn.rollback()
        raise


def identity(conn, kind, value):
    key = conn.execute("SELECT value FROM local_key WHERE id=1").fetchone()[0]
    return hmac.digest(key, (kind + ":" + value).encode(), "sha256").hex()


def bind(conn, ticket, event, sources):
    for src in sources:
        conn.execute("""INSERT OR IGNORE INTO ticket_kb_refs VALUES(?,?,?,?,?,?,?,?,?)""",
                     (ticket, src["knowledge_key"], src["content_revision"], src["product"],
                      event.version, event.component, src["hit_status"], src["action_taken"],
                      json.dumps(src["images"], ensure_ascii=False)))


def stats(conn):
    return [dict(r) for r in conn.execute("""SELECT day,module,state,kb_action,count(*) AS total
        FROM observations GROUP BY day,module,state,kb_action ORDER BY day,module,state""")]
