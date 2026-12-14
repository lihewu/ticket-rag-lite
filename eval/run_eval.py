from pathlib import Path
import sys

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if __package__ in (None, ""):
    sys.path.insert(0, str(PROJECT_ROOT))

import argparse
from datetime import datetime
import hashlib
import json

from eval.health_check import QUESTIONS, load_questions, stale
from src.config import EVAL_DIR, settings
from src.retriever import get_retriever


def evaluate(engine, questions, mode, k):
    hits = reciprocal = wrong = positive = negative = 0
    abstained = accepted_hits = high = high_correct = 0
    details = []
    for question in questions:
        response = engine.search(question["question"], k, mode, question["filters"])
        if response["degraded"]:
            return {"available": False, "reason": "embedding_unavailable"}
        expected = {(s["rel_path"], s["title_path"]) for s in question["expected_sources"]}
        rank = next((i for i, row in enumerate(response["results"], 1)
                     if (row["rel_path"], row["title_path"]) in expected), None)
        if response["hit_status"] == "high":
            high += 1
            high_correct += rank == 1 and not question["should_abstain"]
        if question["should_abstain"]:
            negative += 1
            wrong += response["hit_status"] != "no_match"
        else:
            positive += 1
            abstained += response["hit_status"] == "no_match"
            if rank:
                accepted_hits += response["hit_status"] != "no_match"
                hits += 1
                reciprocal += 1 / rank
        details.append(dict(id=question["id"], rank=rank, confidence=response["confidence"],
                            status=response["hit_status"]))
    return {"available": True, "hit_at_k": hits / positive if positive else None,
            "mrr": reciprocal / positive if positive else None, "in_scope": positive,
            "false_match_rate": wrong / negative if negative else None, "out_of_scope": negative,
            "in_scope_abstentions": abstained, "high": high, "high_correct_at_1": high_correct,
            "accepted_hit_at_k": accepted_hits / positive if positive else None,
            "details": details}


def run(k=5, offline=False):
    engine = get_retriever()
    questions = load_questions()
    if not questions or stale(engine.conn, questions):
        raise ValueError("请先检查评测集与来源")
    hashes = sorted({r[0] for r in engine.conn.execute("SELECT sha256 FROM files WHERE status='active'")})
    params = json.dumps({"retrieval": settings.retrieval, "top_k": k}, sort_keys=True)
    result = {"top_k": k, "retrieval": settings.retrieval, "fingerprint": {
        "parameters": hashlib.sha256(params.encode()).hexdigest(),
        "embedding_model": settings.embedding_model,
        "corpus": hashlib.sha256("".join(hashes).encode()).hexdigest(),
        "questions": hashlib.sha256(QUESTIONS.read_bytes()).hexdigest()}}
    for mode in ("bm25", "vector", "hybrid"):
        if offline and mode != "bm25":
            result[mode] = {"available": False, "reason": "offline"}
        else:
            result[mode] = evaluate(engine, questions, mode, k)
        print(mode, {key: v for key, v in result[mode].items() if key != "details"})
    target = EVAL_DIR / "results" / datetime.now().strftime("%Y%m%d-%H%M%S-%f.json")
    target.parent.mkdir(exist_ok=True)
    target.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--offline", action="store_true", help="只跑 BM25")
    parser.add_argument("--top-k", type=int, default=5)
    args = parser.parse_args()
    print(run(args.top_k, args.offline))
