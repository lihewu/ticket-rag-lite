"""Independent ticket evaluation. Cache only, aggregate output, no self-evaluation."""
from pathlib import Path
import sys

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if __package__ in (None, ""):
    sys.path.insert(0, str(PROJECT_ROOT))

import argparse
from datetime import datetime, timezone
import hashlib
import itertools
import json
from threading import Lock

import yaml

from eval.health_check import load_questions, stale
from src import feedback as fb
from src.bot_policy import reply_context
from src.config import EVAL_DIR, settings
from src.embedder import Embedder, EmbeddingUnavailable
from src.retriever import Retriever, get_retriever

HOLDOUT = EVAL_DIR / "feedback_holdout.jsonl"
CONFIG = PROJECT_ROOT / "retrieval_config.yaml"
_LOCK = Lock()


class Offline(Embedder):
    def request(self, texts, *, retry=False):
        raise EmbeddingUnavailable("holdout_cache_missing")


def candidates():
    # Experimental grid only. No candidate becomes the production default.
    for minimum, alpha, penalty, days in itertools.product((2, 4), (.1, .3), (.5, 1), (60, 180)):
        yield dict(enabled=True, min_samples=minimum, alpha=alpha, neg_weight=penalty,
                   min_factor=.75, max_factor=1.25, half_life_days=days)


def metrics(engine, questions):
    positive = negative = first = hits = refused = false_hits = cites = accurate = 0
    reciprocal = 0.
    for q in questions:
        response = engine.search(q["question"], 5, "hybrid", q["filters"], scenario=q.get("scenario"))
        fb.require(not response["degraded"], "holdout_cache_missing")
        expected = {(r["rel_path"], r["title_path"]) for r in q["expected_sources"]}
        rank = next((i for i, r in enumerate(response["results"], 1)
                     if (r["rel_path"], r["title_path"]) in expected), None)
        abstain = response["hit_status"] == "no_match"
        if reply_context(response)["action"] == "cite":
            cites += 1
            accurate += rank == 1 and not q["should_abstain"]
        if q["should_abstain"]:
            negative += 1
            false_hits += not abstain
        else:
            positive += 1
            refused += abstain
            if rank:
                first += rank == 1
                hits += 1
                reciprocal += 1 / rank
    fb.require(positive and negative, "holdout_classes_required")
    return dict(top1=first / positive, hit_at_5=hits / positive, mrr_at_5=reciprocal / positive,
                false_rejection_rate=refused / positive, false_match_rate=false_hits / negative,
                high_citations=cites, high_accuracy=accurate / cites if cites else None)


def passes(base, trial):
    return (trial["false_match_rate"] <= base["false_match_rate"]
            and base["high_accuracy"] is not None and trial["high_accuracy"] is not None
            and trial["high_accuracy"] >= base["high_accuracy"]
            and trial["top1"] > base["top1"] and trial["mrr_at_5"] > base["mrr_at_5"])


def fingerprint(conn, path):
    corpus = sorted({r[0] for r in conn.execute("SELECT sha256 FROM files WHERE status='active'")})
    return dict(parameters=fb.digest(fb.pack([settings.retrieval, list(candidates()), 5])),
                embedding_model=settings.embedding_model, corpus=fb.digest("".join(corpus)),
                questions=hashlib.sha256(path.read_bytes()).hexdigest(),
                versions=dict(conn.execute("SELECT key,value FROM meta WHERE key IN "
                                           "('index_version','feedback_version')")))


def evaluate(conn, path=HOLDOUT):
    fb.require(path.is_file(), "holdout_missing")
    questions = load_questions(path)
    used = {r[0] for r in conn.execute("SELECT DISTINCT ticket_id_hash FROM knowledge_feedback")}
    # An approved QA generated from a ticket is also training data, even without a label.
    used.update(r[0] for r in conn.execute("""SELECT json_extract(payload_json,'$.ticket_id_hash')
        FROM pending_actions WHERE action_type='draft' AND status='committed'"""))
    seen = set()
    for q in questions:
        fb.require("ticket_id_hash" in q, "holdout_hash_required")
        ticket = fb.ticket_hash(q)
        fb.require(ticket not in used and ticket not in seen, "holdout_overlap")
        seen.add(ticket)
        fb.require(isinstance(q["should_abstain"], bool) and q["question"].strip()
                   and bool(q["expected_sources"]) != q["should_abstain"], "invalid_holdout")
    fb.require(questions and not stale(conn, questions), "stale_holdout")
    engine = Retriever(conn, Offline(), rerank={"enabled": False}, at=datetime.now(timezone.utc))
    baseline = metrics(engine, questions)
    trials = []
    for cfg in candidates():
        engine.rerank = cfg
        result = metrics(engine, questions)
        trials.append(dict(parameters=cfg, metrics=result, passed=passes(baseline, result)))
    best = max((t for t in trials if t["passed"]),
               key=lambda t: (t["metrics"]["mrr_at_5"], t["metrics"]["top1"]), default=None)
    return dict(tickets=len(seen), fingerprint=fingerprint(conn, path), baseline=baseline,
                trials=trials, recommendation=best, passed=bool(best))


def run(conn, path=HOLDOUT):
    conn.execute("BEGIN")
    try:
        before = fingerprint(conn, path) if path.is_file() else None
        result = evaluate(conn, path)
        fb.require(result["fingerprint"] == before, "holdout_changed")
    finally:
        conn.execute("ROLLBACK")
    target = EVAL_DIR / "results" / datetime.now().strftime("feedback-%Y%m%d-%H%M%S-%f.json")
    target.parent.mkdir(exist_ok=True)
    target.write_text(json.dumps(result, indent=2) + "\n", encoding="utf8")
    return result


def configure(conn, report=None):
    """Only the in-process report can be approved. Never trust client-provided coefficients."""
    with _LOCK:
        if report is not None:
            fb.require(fb.summary(conn)["calibration_ready"] and report["passed"]
                       and report["fingerprint"] == fingerprint(conn, HOLDOUT), "stale_report")
        current = settings.retrieval["feedback_rerank"]
        raw = CONFIG.read_text("utf-8-sig")
        fb.require(yaml.safe_load(raw) == settings.retrieval, "configuration_changed")
        changes = report["recommendation"]["parameters"] if report else {"enabled": False}
        new = {**current, **changes}
        lines = raw.splitlines(keepends=True)
        start = next(i for i, line in enumerate(lines) if line.startswith("feedback_rerank:"))
        for i in range(start + 1, len(lines)):
            if lines[i].strip() and not lines[i].startswith((" ", "#")):
                break
            key = lines[i].strip().partition(":")[0]
            if key in changes:
                lines[i] = f"  {key}: {str(changes[key]).lower()}\n"
        text = "".join(lines)
        fb.require(yaml.safe_load(text) == {**settings.retrieval, "feedback_rerank": new}, "invalid_config")
        tmp = CONFIG.with_suffix(".yaml.tmp")
        with tmp.open("x", encoding="utf-8") as output:
            output.write(text)
        tmp.replace(CONFIG)
        settings.retrieval["feedback_rerank"] = new
        return {"enabled": new["enabled"]}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--holdout", type=Path, default=HOLDOUT)
    args = parser.parse_args()
    conn = get_retriever().conn
    progress = fb.summary(conn)
    print("Effective tickets:", progress["effective_tickets"], "/", progress["calibration_reminder_tickets"])
    try:
        print(json.dumps(run(conn, args.holdout), indent=2))
    except fb.FeedbackError as exc:
        parser.exit(2, exc.code + "\n")
    except (ValueError, KeyError, TypeError, OSError):
        parser.exit(2, "invalid_holdout\n")
