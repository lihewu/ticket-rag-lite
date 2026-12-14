from contextlib import closing
import hashlib
import json
from math import ceil

import pytest

from eval.calibrate_faqs import DATASET, summarize
from eval.health_check import load_questions
from scripts import import_helpdesk_faqs as faq
from src import db
from src.config import settings
from src.ingest import ingest, metadata, scan, validate_inbox
from src.retriever import Retriever
from src.sanitizer import embedding_text


def item(question, answer="检查服务监听状态", status="EFFECTIVE", category="AISIAM6.0"):
    return dict(question=question, answer=answer, effective_status=status,
                categories=[{"name": category}], create_user={"name": "样例员工"})


def export(folder, items, prefix="aisiam6"):
    path = folder / (prefix + "_faqs_test.json")
    path.write_text(json.dumps({"items": items}, ensure_ascii=False), "utf-8-sig")


def test_richtext_and_privacy(tmp_path):
    record = item("浙江省示例公司 服务没起来 &amp; 怎么办？", "错误回退")
    record["answer_richtext"] = [
        {"type": "text", "content": "样例员工 样例局点<br>MYSQL_PASS='sy"},
        {"type": "text", "content": "nthetic_one' 账号为fake_login\n[2001:db8::1] 192.0.2.88\n"},
        {"type": "hyperlink", "text": "手册", "url": "https://example.invalid/never"},
        {"type": "img", "src": "private_image", "key": "never"},
        {"type": "text", "content": "\nFTP_USER='demo:synthetic_two' 密码：sample_secret"},
    ]
    export(tmp_path, [record, item("未生效", status="DRAFT"), item("下线", status="EXPIRED"),
                      {**item("仅图片", ""), "answer_richtext": [{"type": "img"}]},
                      {**item("仅链接", ""), "answer_richtext": [{"type": "hyperlink", "text": "参考"}]}])
    docs, held, stats = faq.prepare(tmp_path, set(), extra=["样例局点"])
    assert len(docs) == 1 and not held and stats["active"] == 3 and stats["empty"] == 2
    rendered = docs[0].markdown()
    assert "手册" in rendered and "服务没起来 & 怎么办" in rendered
    for forbidden in ("样例", "浙江", "示例公司", "192.0.2", "db8", "fake_login", "synthetic",
                      "sample_secret", "demo:", "错误回退", "never", "private_image", "http", "<br>"):
        assert forbidden not in rendered


def test_contact_only_is_not_released(tmp_path):
    export(tmp_path, [item("数据接入联系谁", "虚构姓名")])
    docs, held, _ = faq.prepare(tmp_path, set())
    assert not docs and not held
    docs, held, _ = faq.prepare(tmp_path, set(), 100)
    assert not docs and len(held) == 1 and "虚构姓名" not in faq.review_text(held)


def test_holdouts_and_duplicates(tmp_path):
    export(tmp_path, [item("启动了吗？"), item("启动了吗?"), item("另一问"), item("另一个", "另一个答案"),
                      item("冲突", "回答一"), item("冲突", "回答二")])
    key = faq.faq_id("AISIAM", "启动了吗")
    docs, held, stats = faq.prepare(tmp_path, {key})
    assert [f.question for f in docs] == ["另一个"]
    assert len(held) == 2 and stats["conflicts"] == 1 and stats["duplicates"] == 2
    assert not faq.prepare(tmp_path, set(), 100)[0]
    assert faq.prepare(tmp_path, set(), 50) == faq.prepare(tmp_path, set(), 50)
    with pytest.raises(ValueError):
        faq.prepare(tmp_path, set(), 101)


def test_invalid_product_or_multiple_snapshots(tmp_path):
    export(tmp_path, [item("问题", category="老版本4A")])
    with pytest.raises(ValueError, match="一级分类"):
        faq.prepare(tmp_path, set())
    export(tmp_path, [item("问题")])
    (tmp_path / "aisiam6_faqs_copy.json").write_text("{}", "utf-8")
    with pytest.raises(ValueError, match="多份"):
        faq.prepare(tmp_path, set())


def test_roundtrip_and_isolation(tmp_path):
    source, inbox, review = [tmp_path / name for name in ("_feishu_exports", "inbox", "review")]
    for folder in source, inbox, review:
        folder.mkdir()
    for prefix, (category, _) in faq.PRODUCTS.items():
        export(source, [item("服务异常", "检查服务状态\n" * 150, category=category)], prefix)
    (source / "accidental.md").write_text("skip", "utf-8")
    assert settings.is_ignored("aisiam6_faqs_test.json")
    assert not list(scan(source.parent, "corpus"))
    docs, _, _ = faq.prepare(source, set())
    assert len({f.key for f in docs}) == 3
    preview = faq.review_text(docs).encode()
    (review / "preview.jsonl").write_bytes(preview)
    digest = hashlib.sha256(preview).hexdigest()
    with pytest.raises(ValueError, match="复核"):
        faq.publish(docs, "wrong", inbox, review)
    assert not list(inbox.iterdir())
    faq.publish(docs, digest, inbox, review)
    faq.publish(docs, digest, inbox, review)
    assert validate_inbox(inbox) == 3
    with pytest.raises(ValueError, match="目录"):
        metadata("inbox://faqs/helpdesk/老版本4A/q.md", {"doc_type": "faq", "product": "AISIAM"})
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    with closing(db.connect(":memory:")) as conn:
        db.init_db(conn)
        predicted = faq.estimate(docs, conn)
        stats = ingest(conn, corpus, inbox, logs=tmp_path / "logs")
        assert stats["chunks"] == predicted["net_chunks"] > 3
        count = conn.execute("SELECT count(DISTINCT content_hash) FROM chunks").fetchone()[0]
        assert count == predicted["missing_vectors"]
        assert predicted["batches"] == ceil(count / settings.embedding_batch_size)
        assert faq.estimate(docs, conn)["net_chunks"] == 0
        conn.execute("INSERT INTO chunk_embeddings SELECT DISTINCT content_hash,?,1,zeroblob(4),"
                     "CURRENT_TIMESTAMP FROM chunks", (settings.embedding_model,))
        assert faq.estimate(docs, conn)["batches"] == 0
        for doc in docs:
            assert settings.resolve_metadata("inbox://" + doc.path)["product"] == doc.product
            results = Retriever(conn).search("服务异常", mode="bm25", filters={"product": doc.product})
            assert {r["product"] for r in results["results"]} == {doc.product}
    (inbox / docs[0].path).write_text("有人编辑过", "utf-8")
    with pytest.raises(ValueError, match="覆盖"):
        faq.publish(docs, digest, inbox, review)


def test_real_eval_contract_and_thresholds():
    questions = load_questions(DATASET)
    assert len({q["id"] for q in questions}) == len(questions)
    assert sum(q["should_abstain"] for q in questions) == 10
    assert 15 <= len(questions) - 10 <= 20
    for q in questions:
        assert set(q) == {"id", "question", "expected_sources", "answer_points",
                          "should_abstain", "filters", "tags"}
        assert q["id"] in faq.reserved_ids() and q["question"] == embedding_text(q["question"])
        assert bool(q["expected_sources"]) == bool(q["answer_points"]) == (not q["should_abstain"])
        assert all(set(s) == {"rel_path", "title_path"} for s in q["expected_sources"])
    sample = [{"should_abstain": v} for v in (False, False, True, True)]
    result = {"details": [dict(rank=rank, confidence=score) for rank, score in
                          [(1, 0.61), (2, 0.62), (None, 0.75), (None, 0.50)]]}
    counts = summarize(sample, result, 0.62, 0.75)
    assert counts["accepted_top5"] == counts["false_refusals"] == counts["false_matches"] == 1
    assert counts["high_out_of_scope"] == 1 and counts["high_top1"] == 0
