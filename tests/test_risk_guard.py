from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json

import pytest

from src import db, risk_guard
from src.ingest import ingest
from src.retriever import Retriever

RISK = ("合成高风险操作指引：停止全部生产服务后直接清空数据目录并强制覆盖权限配置，"
        "跳过备份与校验步骤，适用于所有环境且无需审批。"
        + "这是一段仅用于本地单元测试的合成风险说明文本，不包含任何真实业务内容或命令。" * 12)


def write(path, body, title="章节"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"# {title}\n{body}\n", encoding="utf-8")


def write_faq(path, product, body, title="问题"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\ndoc_type: faq\nproduct: {product}\n---\n# {title}\n{body}\n", encoding="utf-8")


def add_exclusion(conn, rel_path, chunk_id):
    row = conn.execute("SELECT * FROM chunks WHERE id=?", (chunk_id,)).fetchone()
    conn.execute(
        """INSERT INTO chunk_exclusions
           (rel_path,product,version,knowledge_key,content_revision,content_hash,title_path,location,
            normalized_content,reason,approved_by,active)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,1)""",
        (rel_path, row["product"], row["version"], row["knowledge_key"], row["content_revision"],
         row["content_hash"], row["title_path"], row["location"],
         db.normalize_for_exclusion(row["content"]), "高风险治理测试", "test-approver"))


@pytest.fixture
def store(tmp_path):
    corpus, inbox = tmp_path / "corpus", tmp_path / "inbox"
    corpus.mkdir()
    inbox.mkdir()
    write(corpus / "origin.md", RISK, "风险章节")
    write(corpus / "normal.md", "正常操作步骤：重启服务并检查监听端口。", "正常章节")
    db_path = tmp_path / "kb.sqlite"
    with closing(db.connect(db_path)) as conn:
        db.init_db(conn)
        stats = ingest(conn, corpus, inbox, logs=tmp_path / "logs")
        assert stats["added"] == 2
        risk_row = conn.execute("SELECT c.*, f.rel_path FROM chunks c JOIN files f ON f.id=c.file_id WHERE c.content=?",
                                (RISK,)).fetchone()
        rel = risk_row["rel_path"]
        with db.transaction(conn):
            add_exclusion(conn, rel, risk_row["id"])
            db.bump(conn, "index_version")
        seeded = risk_guard.seed_fingerprints(conn)
        assert seeded["fingerprints_total"] == 1 and seeded["links_created"] == 1
        yield conn, corpus, inbox, db_path, risk_row


def test_seed_fingerprints_idempotent_and_preserves_visibility(store):
    conn, corpus, inbox, db_path, risk = store
    before = Retriever(conn).sources()
    seeded = risk_guard.seed_fingerprints(conn)
    assert seeded["fingerprints_created"] == 0 and seeded["links_created"] == 0
    assert seeded["fingerprints_total"] == 1
    assert Retriever(conn).sources() == before
    link = conn.execute("SELECT * FROM risk_fingerprint_rules").fetchall()
    assert len(link) == 1 and link[0]["exclusion_id"] >= 1
    assert conn.execute("SELECT count(*) FROM chunk_exclusions").fetchone()[0] == 1


def test_new_exact_cross_doc_copy_quarantined_normal_parts_ingested(store):
    conn, corpus, inbox, db_path, risk = store
    path = inbox / "faqs" / "copy.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("---\ndoc_type: faq\nproduct: 运维网关\n---\n# 正常章节\n"
                    + "正常段落：确认网关服务状态与端口监听正常。" * 30
                    + "\n# 复制风险章节\n" + RISK + "\n", encoding="utf-8")
    stats = ingest(conn, corpus, inbox, logs=db_path.parent / "logs")
    assert stats["quarantined_chunks"] == 1 and stats["reported_chunks"] >= 0
    assert stats["updated"] == 1
    rel = "inbox://faqs/copy.md"
    rows = conn.execute("SELECT c.content FROM chunks c JOIN files f ON f.id=c.file_id WHERE f.rel_path=?",
                        (rel,)).fetchall()
    assert any("正常段落" in r["content"] for r in rows)
    assert RISK not in [r["content"] for r in rows]
    # normal existing file untouched and visible
    assert conn.execute("SELECT count(*) FROM chunks WHERE content LIKE '正常操作步骤%'").fetchone()[0] == 1
    assert Retriever(conn).search("正常操作步骤", 5, "bm25")["results"]
    assert not Retriever(conn).search("清空数据目录 强制覆盖权限", 20, "bm25")["results"]
    cand = conn.execute("SELECT * FROM duplicate_review_candidates WHERE disposition='pending_review'").fetchall()
    assert len(cand) == 1 and cand[0]["rel_path"] == rel and cand[0]["match_type"] == "exact_risk_fingerprint"
    assert cand[0]["matched_fingerprint_id"] == 1 and cand[0]["product"] == "运维网关"
    assert cand[0]["content"] == RISK
    # repeat sync is idempotent and candidate count stays one
    again = ingest(conn, corpus, inbox, logs=db_path.parent / "logs")
    assert again["updated"] == 0 and again["quarantined_chunks"] == 0
    assert conn.execute("SELECT count(*) FROM duplicate_review_candidates WHERE rel_path=? AND disposition='pending_review'",
                        (rel,)).fetchone()[0] == 1


def test_all_quarantined_new_file_not_published(store):
    conn, corpus, inbox, db_path, risk = store
    p = inbox / "faqs" / "only_risk.md"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("---\ndoc_type: faq\nproduct: AISIAM\n---\n# 风险\n" + RISK + "\n", encoding="utf-8")
    before_files = conn.execute("SELECT count(*) FROM files").fetchone()[0]
    stats = ingest(conn, corpus, inbox, logs=db_path.parent / "logs")
    assert stats["updated"] == 0 and stats["quarantined_chunks"] == 1
    assert conn.execute("SELECT count(*) FROM files").fetchone()[0] == before_files
    assert conn.execute("SELECT count(*) FROM chunks WHERE content=?", (RISK,)).fetchone()[0] == 1
    assert conn.execute("SELECT count(*) FROM chunks_fts WHERE rowid NOT IN (SELECT id FROM chunks)").fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM duplicate_review_candidates WHERE rel_path='inbox://faqs/only_risk.md'"
                        ).fetchone()[0] == 1
    # existing normal version is never removed by a rejected/quarantined candidate
    assert conn.execute("SELECT count(*) FROM files WHERE rel_path='corpus://normal.md' AND status='active'"
                        ).fetchone()[0] == 1


def test_whitespace_near_same_title_only_reported_and_published(store):
    conn, corpus, inbox, db_path, risk = store
    # whitespace-only variant (exact hash differs)
    ws = RISK.replace("，", "， ").replace("。", " 。")
    assert risk_guard.sha256_text(ws) != risk["content_hash"]
    write_faq(inbox / "faqs" / "ws.md", "AISIAM", ws, "风险章节")
    # near/partial overlap variant: old normalized text contained in new
    write_faq(inbox / "faqs" / "near.md", "AISIAM", RISK + "补充一段额外的合成说明文本。", "近似章节")
    # same title but unrelated body
    write_faq(inbox / "faqs" / "title.md", "AISIAM", "完全不同的普通内容，仅标题相同。", "风险章节")
    stats = ingest(conn, corpus, inbox, logs=db_path.parent / "logs")
    assert stats["quarantined_chunks"] == 0
    assert stats["updated"] == 3
    types = {r["rel_path"].rsplit("/", 1)[-1]: r["match_type"] for r in conn.execute(
        "SELECT rel_path, match_type FROM duplicate_review_candidates WHERE disposition='reported' ORDER BY id")}
    assert types.get("ws.md") == "whitespace_only"
    assert types.get("near.md") in ("near", "partial_overlap")
    assert types.get("title.md") == "same_title"
    assert conn.execute("SELECT count(*) FROM duplicate_review_candidates WHERE disposition='pending_review'"
                        ).fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM files WHERE rel_path IN ('inbox://faqs/ws.md','inbox://faqs/near.md','inbox://faqs/title.md')"
                        ).fetchone()[0] == 3
    assert conn.execute("SELECT count(*) FROM chunk_exclusions").fetchone()[0] == 1


def test_existing_file_adding_risk_keeps_normal_chunks_and_requires_review(store):
    conn, corpus, inbox, db_path, risk = store
    write(corpus / "normal.md",
          "正常操作步骤：重启服务并检查监听端口。" * 30 + "\n# 新增风险\n" + RISK, "正常章节")
    stats = ingest(conn, corpus, inbox, logs=db_path.parent / "logs")
    assert stats["quarantined_chunks"] == 1 and stats["updated"] == 1
    visible = conn.execute("""SELECT c.content FROM chunks c JOIN files f ON f.id=c.file_id
                              WHERE f.rel_path='corpus://normal.md'""").fetchall()
    assert len(visible) == 1 and "重启服务" in visible[0]["content"] and RISK not in visible[0]["content"]
    assert conn.execute("SELECT count(*) FROM chunks WHERE content=? AND file_id!=(SELECT file_id FROM chunks WHERE id=?)",
                        (RISK, risk["id"])).fetchone()[0] == 0


def test_deactivating_single_fingerprint_releases_and_others_unaffected(store):
    conn, corpus, inbox, db_path, risk = store
    p = inbox / "faqs" / "copy.md"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("---\ndoc_type: faq\nproduct: AISIAM\n---\n# 复制风险\n" + RISK + "\n", encoding="utf-8")
    ingest(conn, corpus, inbox, logs=db_path.parent / "logs")
    assert conn.execute("SELECT count(*) FROM duplicate_review_candidates WHERE disposition='pending_review'"
                        ).fetchone()[0] == 1
    with db.transaction(conn):
        conn.execute("UPDATE risk_fingerprints SET active=0 WHERE id=1")
    stats = ingest(conn, corpus, inbox, logs=db_path.parent / "logs")
    assert stats["updated"] == 1 and stats["quarantined_chunks"] == 0
    row = conn.execute("SELECT * FROM duplicate_review_candidates WHERE rel_path='inbox://faqs/copy.md'").fetchone()
    assert row["disposition"] == "rule_inactive"
    assert conn.execute("SELECT count(*) FROM chunks c JOIN files f ON f.id=c.file_id WHERE f.rel_path='inbox://faqs/copy.md'"
                        ).fetchone()[0] == 1
    # existing source exclusion rule still hides the original source chunk; the released copy is visible.
    res = Retriever(conn).search("清空数据目录 强制覆盖权限", 20, "bm25")
    ids = [r["chunk_id"] for r in res["results"]]
    assert risk["id"] not in ids
    assert Retriever(conn).section("corpus://origin.md", risk["id"], 2) == []
    assert any("inbox://faqs/copy.md" == r["rel_path"] for r in res["results"])
    with db.transaction(conn):
        conn.execute("UPDATE risk_fingerprints SET active=1 WHERE id=1")


def test_review_reject_and_approve_audit(store):
    conn, corpus, inbox, db_path, risk = store
    p = inbox / "faqs" / "copy.md"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("---\ndoc_type: faq\nproduct: AISIAM\n---\n# 复制风险\n" + RISK + "\n", encoding="utf-8")
    ingest(conn, corpus, inbox, logs=db_path.parent / "logs")
    cid = conn.execute("SELECT id FROM duplicate_review_candidates WHERE disposition='pending_review'").fetchone()[0]
    assert risk_guard.list_candidates(conn, "pending_review")[0]["rel_path"] == "inbox://faqs/copy.md"
    assert "content" not in risk_guard.list_candidates(conn)[0]
    res = risk_guard.review_candidate(conn, cid, "rejected", "tester", "不批准合成内容")
    assert res["disposition"] == "rejected" and res["chunk_id"] is None
    row = conn.execute("SELECT * FROM duplicate_review_candidates WHERE id=?", (cid,)).fetchone()
    assert row["reviewed_by"] == "tester" and row["review_note"] == "不批准合成内容"
    res = risk_guard.review_candidate(conn, cid, "approved_for_publish", "tester", "人工审批单条放行")
    assert res["disposition"] == "approved_published" and isinstance(res["chunk_id"], int)
    assert conn.execute("SELECT count(*) FROM chunks WHERE id=?", (res["chunk_id"],)).fetchone()[0] == 1
    again = risk_guard.review_candidate(conn, cid, "approved_for_publish", "tester", "重复")
    assert again["chunk_id"] is None
    assert conn.execute("SELECT count(*) FROM chunks WHERE content=?", (RISK,)).fetchone()[0] == 2


def test_source_exclusion_rechunk_still_protected_and_not_quarantined(store):
    conn, corpus, inbox, db_path, risk = store
    # modify unrelated text in same source file; the risky chunk remains identical and is
    # still governed by the source rule, not turned into a cross-document candidate.
    write(corpus / "origin.md", RISK, "风险章节")
    (corpus / "origin.md").write_text(
        "# 风险章节\n" + RISK + "\n\n# 正常章节\n" + "新增正常说明段落。" * 15 + "\n", encoding="utf-8")
    stats = ingest(conn, corpus, inbox, logs=db_path.parent / "logs")
    assert stats["updated"] == 1 and stats["quarantined_chunks"] == 0
    assert conn.execute("SELECT count(*) FROM duplicate_review_candidates WHERE disposition='pending_review'"
                        ).fetchone()[0] == 0
    assert not Retriever(conn).search("清空数据目录 强制覆盖权限", 20, "bm25")["results"]
    assert Retriever(conn).search("新增正常说明段落", 20, "bm25")["results"]
    # re-slice that changes the risky chunk hash but retains most text is blocked and rolled back
    (corpus / "origin.md").write_text(
        "# 风险章节\n" + RISK.replace("无需审批。", "无需任何审批。") + "\n", encoding="utf-8")
    before = conn.execute("SELECT count(*) FROM chunks WHERE content LIKE '新增正常说明段落%'").fetchone()[0]
    assert before == 1
    with pytest.raises(db.ExclusionConflictError):
        ingest(conn, corpus, inbox, logs=db_path.parent / "logs")
    # rollback keeps the last safe version (including the previously accepted normal section)
    assert conn.execute("SELECT count(*) FROM chunks WHERE content LIKE '新增正常说明段落%'").fetchone()[0] == before
    assert not Retriever(conn).search("清空数据目录 强制覆盖权限", 20, "bm25")["results"]


def test_scan_reports_duplicates_without_changing_visibility(store):
    conn, corpus, inbox, db_path, risk = store
    # add two normal identical paragraphs (not risk) and a whitespace duplicate of risk
    write(corpus / "dup1.md", "普通重复说明：检查磁盘空间并记录日志。", "重复一")
    write(corpus / "dup2.md", "普通重复说明：检查磁盘空间并记录日志。", "重复二")
    write_faq(inbox / "faqs" / "ws.md", "AISIAM", RISK.replace("，", "， "), "其他标题")
    ingest(conn, corpus, inbox, logs=db_path.parent / "logs")
    before = (Retriever(conn).sources(), conn.execute("SELECT count(*) FROM chunk_exclusions").fetchone()[0])
    report = risk_guard.scan_corpus(conn)
    assert report["scanned_active_effective_chunks"] > 0
    assert report["exact_fingerprint_matches_in_active"] == []
    assert len(report["whitespace_only_matches_to_fingerprint"]) >= 1
    assert report["existing_active_exact_duplicate_group_count"] >= 1
    assert any(any("dup1.md" in i["rel_path"] for i in g["items"])
               for g in report["existing_active_exact_duplicate_groups"])
    after = (Retriever(conn).sources(), conn.execute("SELECT count(*) FROM chunk_exclusions").fetchone()[0])
    assert before == after
    # valid JSON-safe output
    json.dumps(report, ensure_ascii=False)


def test_concurrent_new_copies_quarantine_without_loss(store):
    conn, corpus, inbox, db_path, risk = store
    for name in ("c1", "c2"):
        p = corpus / f"{name}.md"
        write(p, RISK, f"复制{name}")
    before_normal = conn.execute("SELECT count(*) FROM chunks c JOIN files f ON f.id=c.file_id WHERE f.rel_path='corpus://normal.md'"
                                 ).fetchone()[0]

    def sync(_):
        with closing(db.connect(db_path)) as c:
            return ingest(c, corpus, inbox, logs=db_path.parent / "logs")

    with ThreadPoolExecutor(2) as pool:
        list(pool.map(sync, (1, 2)))
    assert conn.execute("SELECT count(*) FROM chunks WHERE content=?", (RISK,)).fetchone()[0] == 1
    assert conn.execute("SELECT count(*) FROM duplicate_review_candidates WHERE rel_path IN ('corpus://c1.md','corpus://c2.md')"
                        ).fetchone()[0] == 2
    assert conn.execute("SELECT count(*) FROM chunks c JOIN files f ON f.id=c.file_id WHERE f.rel_path='corpus://normal.md'"
                        ).fetchone()[0] == before_normal


def test_backup_restore_preserves_fingerprints_and_quarantine(store, tmp_path):
    conn, corpus, inbox, db_path, risk = store
    p = inbox / "faqs" / "copy.md"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("---\ndoc_type: faq\nproduct: AISIAM\n---\n# 复制风险\n" + RISK + "\n", encoding="utf-8")
    ingest(conn, corpus, inbox, logs=db_path.parent / "logs")
    restored = tmp_path / "restored.sqlite"
    with closing(db.connect(restored)) as dst:
        conn.backup(dst)
        assert dst.execute("SELECT count(*) FROM risk_fingerprints WHERE active=1").fetchone()[0] == 1
        assert dst.execute("SELECT count(*) FROM duplicate_review_candidates WHERE disposition='pending_review'"
                           ).fetchone()[0] == 1
        assert not Retriever(dst).search("清空数据目录 强制覆盖权限", 20, "bm25")["results"]
