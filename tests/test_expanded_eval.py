from contextlib import closing
import json

import pytest

from eval.calibrate_faqs import DATASET
from eval.evaluate_expanded import CacheOnly, LABELS, build_questions, compare
from eval.health_check import load_questions
from scripts.import_helpdesk_faqs import reserved_ids
from src import db
from src.bot_policy import reply_context, ticket_filters
from src.retriever import Retriever


@pytest.fixture
def corpus():
    with closing(db.connect(":memory:")) as conn:
        db.init_db(conn)
        with db.transaction(conn):
            for i, product in enumerate(("老版本4A", "AISIAM"), 1):
                path = f"inbox://faqs/helpdesk/{product}/demo{i}.md"
                conn.execute("""INSERT INTO files
                    (id,rel_path,abs_path,file_type,doc_type,product,sha256,mtime,updated_at)
                    VALUES (?,?,?,'md','faq',?,'demo',0,'today')""",
                             (i, path, path, product))
                db.insert_chunk(conn, i, 0, "Redis", title_path="合成测试标题")
        yield conn


def example():
    original = dict(id="case", question="Redis", expected_sources=[], answer_points=[],
                    should_abstain=True, tags=[], filters={})
    label = dict(id="case", product="老版本4A", should_abstain=False,
                 faq={"key": "demo1", "sha256": "demo"}, answer_points=["测试要点"])
    return original, label


def test_labels_cover_all_questions_without_copying_faq_titles():
    labels = json.loads(LABELS.read_text("utf-8"))
    assert {q["id"] for q in load_questions(DATASET)} == {x["id"] for x in labels}
    assert len(labels) == 26 and sum(x["should_abstain"] for x in labels) == 9
    for label in labels:
        if "faq" in label:
            assert set(label["faq"]) == {"key", "sha256"}
            assert label["faq"]["key"] not in reserved_ids()


def test_local_labels_do_not_change_original(corpus):
    original, label = example()
    questions = build_questions(corpus, [original], [label], set())
    assert original["should_abstain"] and original["expected_sources"] == []
    assert not questions[0]["should_abstain"]
    assert questions[0]["expected_sources"] == [
        dict(rel_path="inbox://faqs/helpdesk/老版本4A/demo1.md", title_path="合成测试标题")]
    assert questions[0]["filters"] == {"product": ["老版本4A"]}
    with pytest.raises(ValueError, match="一一对应"):
        build_questions(corpus, [original], [label, label], set())
    with pytest.raises(ValueError, match="留出"):
        build_questions(corpus, [original], [label], {"demo2"})
    with pytest.raises(ValueError, match="拒答"):
        build_questions(corpus, [original], [dict(label, should_abstain=True)], set())


@pytest.mark.parametrize("field,value", [("sha256", "changed"), ("status", "superseded")])
def test_reject_changed_faq(corpus, field, value):
    original, label = example()
    with db.transaction(corpus):
        corpus.execute(f"UPDATE files SET {field}=? WHERE id=1", (value,))
    with pytest.raises(ValueError, match="失效"):
        build_questions(corpus, [original], [label], set())


def test_cache_only_fails_closed(corpus):
    original, _ = example()
    with pytest.raises(RuntimeError, match="不会请求"):
        CacheOnly().request(["fake"])
    with pytest.raises(RuntimeError, match="降级"):
        compare(Retriever(corpus, CacheOnly()), [original])


def test_product_routing(corpus):
    engine = Retriever(corpus, CacheOnly())
    for product in ("老版本4A", "AISIAM"):
        response = engine.search("Redis", mode="bm25", filters=ticket_filters(product))
        assert [r["product"] for r in response["results"]] == [product]
    assert "运维网关" in ticket_filters("AISIAM")["product"]
    for filters in (ticket_filters("AISCSA6.0"), ticket_filters("AISIAM", deployment=True)):
        assert engine.search("Redis", mode="bm25", filters=filters)["results"] == []
    with pytest.raises(ValueError, match="确认"):
        ticket_filters("未知产品")


@pytest.mark.parametrize("status,degraded,mode,confidence,sim,expected", [
    ("high", False, "hybrid", 0.9, 0.85, "cite"),
    ("high", False, "vector", 0.9, 0.9, "cite"),
    ("high", False, "hybrid", 0.9, 0.4, "review"),
    ("high", True, "hybrid", 0.9, 0.9, "review"),
    ("high", False, "bm25", None, None, "review"),
    ("low", False, "hybrid", 0.65, 0.65, "review"),
    ("no_match", False, "hybrid", 0.45, 0.45, "clarify"),
])
def test_bot_never_quotes_unverified_candidates(status, degraded, mode, confidence, sim, expected):
    first = dict(content="synthetic-marker", vector_sim=sim)
    response = dict(hit_status=status, degraded=degraded, mode_used=mode, confidence=confidence,
                    results=[first, dict(content="unrelated", vector_sim=0.1)])
    context = reply_context(response)
    assert context["action"] == expected
    assert context["sources"] == ([first] if expected == "cite" else [])
    assert "unrelated" not in str(context)
    if expected != "cite":
        assert "synthetic-marker" not in str(context)
