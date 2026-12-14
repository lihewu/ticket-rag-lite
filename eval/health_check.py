from pathlib import Path
import sys

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if __package__ in (None, ""):
    sys.path.insert(0, str(PROJECT_ROOT))

import argparse
from datetime import datetime
import json

from src.config import EVAL_DIR
from src.retriever import get_retriever

QUESTIONS = EVAL_DIR / "eval_questions.jsonl"


def load_questions(path=QUESTIONS):
    return [json.loads(line) for line in path.read_text("utf-8-sig").splitlines() if line.strip()]


def stale(conn, questions):
    sources = {tuple(r) for r in conn.execute(
        """SELECT DISTINCT f.rel_path,c.title_path FROM files f JOIN chunks c ON c.file_id=f.id
           WHERE f.status='active'""")}
    return [q for q in questions if not q["should_abstain"] and (
        not q["expected_sources"] or any(
            (ref["rel_path"], ref["title_path"]) not in sources for ref in q["expected_sources"]))]


def archive(questions, invalid, path=QUESTIONS):
    directory = path.parent / "archived"
    directory.mkdir(exist_ok=True)
    destination = directory / datetime.now().strftime("stale-%Y%m%d-%H%M%S-%f.jsonl")
    with destination.open("x", encoding="utf-8") as output:
        for q in invalid:
            output.write(json.dumps(q, ensure_ascii=False) + "\n")
    tmp = path.with_suffix(".jsonl.tmp")
    with tmp.open("x", encoding="utf-8") as output:
        for q in questions:
            if q not in invalid:
                output.write(json.dumps(q, ensure_ascii=False) + "\n")
    tmp.replace(path)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--archive", action="store_true")
    args = parser.parse_args()
    questions = load_questions()
    invalid = stale(get_retriever().conn, questions)
    print("questions", len(questions), "stale", [q["id"] for q in invalid])
    if invalid and args.archive:
        archive(questions, invalid)
    elif invalid:
        sys.exit(1)
