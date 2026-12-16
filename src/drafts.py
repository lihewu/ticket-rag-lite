"""Local draft staging. No model calls or corpus scans during publication."""
import json
import re
from threading import RLock

import yaml

from src import db, feedback as fb
from src.config import INBOX_DIR, PROJECT_ROOT, settings
from src.embedder import Embedder
from src.ingest import ingest, validate_inbox
from src.parsers.md_parser import frontmatter
from src.retriever import Retriever

DRAFTS = PROJECT_ROOT / "kb_drafts"
_LOCK = RLock()


def draft_paths():
    return [p for p in sorted(DRAFTS.glob("*.md")) if re.fullmatch("[a-f0-9]{64}", p.stem)
            and not p.is_symlink() and p.is_file()]


def _receipt(conn, did):
    row = conn.execute("""SELECT * FROM pending_actions WHERE idempotency_key=?""", (did,)).fetchone()
    if row:
        fb.require(row["action_type"] == "draft", "key_conflict")
        fb.require(fb.digest(row["payload_json"]) == row["payload_sha256"], "draft_changed")
        receipt = json.loads(row["payload_json"])
        receipt.pop("ticket_id_hash", None)
        return receipt


def save(conn, data):
    with _LOCK, db.transaction(conn):
        return create(conn, data)


def create(conn, data):
    did = fb.request_key(data)
    prior = _receipt(conn, did)
    if prior:
        return prior
    sc = fb.scenario(data)
    kind = data.get("doc_type", "ticket")
    fb.require(kind in ("ticket", "faq"))
    problem = fb.field(data, "problem", 4000)
    steps = fb.field(data, "steps", 12000)
    fb.require(problem and steps, "missing_problem_or_steps")
    meta = dict(sc, doc_type=kind, knowledge_id="qa-" + did)
    if any(k in data for k in ("ticket_id", "raw_ticket_id", "ticket_id_hash")):
        meta["ticket_id_hash"] = fb.ticket_hash(data)
    if data.get("knowledge_key"):
        meta["related_knowledge"] = fb.source(conn, data, sc["product"])["knowledge_key"]
    text = "---\n" + yaml.safe_dump(meta, allow_unicode=True, sort_keys=False) + "---\n\n"
    for title, value in (("问题现象", problem), ("根因定位", fb.field(data, "cause")),
                         ("处理步骤", steps), ("验证结果", fb.field(data, "verification"))):
        if value:
            text += f"## {title}\n\n{value}\n\n"
    similar = Retriever(conn).search(problem, 3, "bm25", {"product": sc["product"]})["results"]
    receipt = dict(draft_id=did, sha256=fb.digest(text), similar=[
        {k: r[k] for k in ("knowledge_key", "content_revision", "title_path")} for r in similar])
    DRAFTS.mkdir(exist_ok=True)
    fb.require(DRAFTS.resolve() == DRAFTS.absolute(), "unsafe_directory")
    target = DRAFTS / (did + ".md")
    ts = fb.now()
    payload = fb.pack(dict(receipt, ticket_id_hash=meta.get("ticket_id_hash")))
    conn.execute("""INSERT INTO pending_actions VALUES(?,'draft',?,?,'local',?,'pending',?,?,'')""",
                 (did, payload, fb.digest(payload), did, "", ts))
    with target.open("x", encoding="utf8", newline="\n") as stream:
        stream.write(text)
    return receipt


def previews(conn):
    with _LOCK:
        out = []
        for path in draft_paths():
            receipt = _receipt(conn, path.stem)
            if receipt is not None:
                body = path.read_text("utf8")
                if fb.digest(body) == receipt["sha256"]:
                    out.append(dict(receipt, body=body))
        return out


def review(conn, items, *, publish):
    """Release exactly the reviewed immutable files. Roll back new copies if validation fails."""
    fb.require(isinstance(items, list) and items)
    with _LOCK:
        known = {r["draft_id"]: r for r in previews(conn)}
        chosen = {}
        for item in items:
            fb.require(isinstance(item, dict))
            did = item.get("draft_id")
            fb.require(did in known and known[did]["sha256"] == item.get("sha256"), "draft_changed")
            chosen[did] = known[did]["body"]
        if publish:
            staged = []
            only = set()
            try:
                for did, text in chosen.items():
                    kind = frontmatter(text)[0]["doc_type"]
                    folder = INBOX_DIR / ("tickets" if kind == "ticket" else "faqs")
                    fb.require(folder.resolve() == folder.absolute(), "unsafe_directory")
                    folder.mkdir(parents=True, exist_ok=True)
                    dest = folder / (did + ".md")
                    if dest.exists():
                        fb.require(not dest.is_symlink() and dest.read_text("utf8") == text, "existing_file")
                    else:
                        with dest.open("x", encoding="utf8", newline="\n") as stream:
                            staged.append(dest)
                            stream.write(text)
                    only.add("inbox://" + dest.relative_to(INBOX_DIR).as_posix())
                validate_inbox(INBOX_DIR)
                ingest(conn, inbox=INBOX_DIR, only=only)
            except BaseException:
                for dest in staged:
                    dest.unlink(missing_ok=True)
                raise
        with db.transaction(conn):
            for did in chosen:
                conn.execute("UPDATE pending_actions SET status=?, committed_at=? WHERE proposal_id=?",
                             ("committed" if publish else "cancelled", fb.now(), did))
        for did in chosen:
            (DRAFTS / (did + ".md")).unlink()
        return {"published" if publish else "discarded": len(chosen)}


def embedding_plan(conn, *, confirm=None):
    embedder = Embedder(settings)
    hashes = [r["content_hash"] for r in embedder.pending(conn)]
    size = settings.embedding_batch_size
    plan = dict(chunks=len(hashes), batches=(len(hashes) + size - 1) // size,
                fingerprint=fb.digest(fb.pack([hashes, size, embedder.model, settings.embedding_base_url])))
    if confirm is not None:
        fb.require(plan == confirm and hashes, "embedding_plan_changed")
        return {"embedded": embedder.populate(conn, expected_hashes=hashes)}
    return plan
