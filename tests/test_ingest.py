from contextlib import closing
from zipfile import ZipFile

import pytest
from docx import Document
from openpyxl import Workbook

from scripts.backup_kb import backup
from src import db
from src.ingest import ingest, validate_inbox
from src.parsers import PARSERS


def test_formats(tmp_path):
    word = Document()
    word.styles.add_style("TOC 1", 1)
    word.add_paragraph("skip this", "TOC 1")
    word.add_heading("Title", 1)
    word.add_paragraph("pwd=sample")
    word.add_table(rows=1, cols=1).cell(0, 0).text = "cell text"
    path = tmp_path / "word.docx"
    word.save(path)
    doc = PARSERS[".docx"](path, "corpus://word.docx", assets=tmp_path / "assets")
    assert doc.stats["toc"] == 1 and doc.chunks[0].title_path == "Title"
    assert doc.chunks[0].content == "pwd=[REDACTED]\ncell text"
    book = Workbook()
    book.active.append(["id", "message"])
    for i in range(10):
        book.active.append([i, "a" * 200])
    path = tmp_path / "table.xlsx"
    book.save(path)
    chunks = PARSERS[".xlsx"](path, "corpus://table.xlsx").chunks
    assert len(chunks) > 1 and all(c.content.startswith("id | message\n") for c in chunks)


def test_excel_incorrect_dimensions_and_sparse_rows(tmp_path):
    book = Workbook()
    sheet = book.active
    sheet.title = "Issues"
    sheet.append(["id", "description"])
    sheet["C4"] = "last column"
    sheet["B9"] = "password=dummysecret"
    book.create_sheet("Single")["A1"] = "one cell"
    book.create_sheet("Empty")
    book.create_sheet("Other")["B2"] = "second sheet"
    original = tmp_path / "normal.xlsx"
    exported = tmp_path / "export.xlsx"
    book.save(original)
    with ZipFile(original) as source, ZipFile(exported, "w") as target:
        for name in source.namelist():
            data = source.read(name)
            if name == "xl/worksheets/sheet1.xml":
                assert b'ref="A1:C9"' in data
                data = data.replace(b'ref="A1:C9"', b'ref="A1"')
            target.writestr(name, data)

    chunks = PARSERS[".xlsx"](exported, "corpus://export.xlsx").chunks
    assert chunks == PARSERS[".xlsx"](original, "corpus://normal.xlsx").chunks
    assert [c.title_path for c in chunks] == ["Issues", "Single", "Other"]
    assert chunks[0].location == "Sheet:Issues Row 4-9"
    assert "last column" in chunks[0].content
    assert "dummysecret" not in chunks[0].content
    assert "[REDACTED]" in chunks[0].content
    assert "one cell" in chunks[1].content and "second sheet" in chunks[2].content


def test_statistics_snapshot_exclusion_is_scoped():
    from src.config import settings

    name = "4_2026年身份安全统计-20260820更新.xlsx"
    assert settings.is_ignored("raw/bitable/" + name)
    assert not settings.is_ignored("raw/sheet/" + name)
    assert not settings.is_ignored("raw/bitable/other.xlsx")


def test_sync_exclusions_and_backup(tmp_path):
    corpus, inbox = tmp_path / "corpus", tmp_path / "inbox"
    corpus.mkdir()
    inbox.mkdir()
    sql = corpus / "load.sql"
    sql.write_text("-- SELECT 1\nINSERT INTO t VALUES ('; CREATE TABLE t');", "utf-8")
    (corpus / "run.sh").write_text("check() {\nFTP_USER='dummy:sample'\n}", "utf-8")
    (corpus / "plain_acl.yml").write_text("secretKey: sample", "utf-8")
    (inbox / "TEMPLATE.md").write_text("ignore", "utf-8")
    md = corpus / "guide.md"
    md.write_text("## start\nalpha", "utf-8")
    path = tmp_path / "test.sqlite"
    with closing(db.connect(path)) as conn:
        db.init_db(conn)

        def sync():
            return ingest(conn, corpus, inbox, logs=tmp_path / "logs")

        assert sync()["files"] == 3
        assert sync()["updated"] == 0
        assert "sample" not in (tmp_path / "logs/redactions.jsonl").read_text("utf-8")
        sql.write_text("CREATE TABLE t(id INT);", "utf-8")
        md.write_text("## config\nbeta", "utf-8")
        assert sync()["updated"] == 2
        assert not conn.execute("SELECT 1 FROM chunks_fts WHERE chunks_fts MATCH 'alpha OR sample'").fetchone()
        snap = backup(path, tmp_path / "copies")
        md.rename(corpus / "a.template.md")
        assert sync()["removed"] == 1
        assert not conn.execute("SELECT 1 FROM chunks_fts WHERE chunks_fts MATCH 'beta'").fetchone()
        with closing(db.connect(snap)) as copy:
            assert copy.execute("SELECT count(*) FROM files").fetchone()[0] == 4
        (inbox / "faqs").mkdir()
        bad = inbox / "faqs" / "issue.md"
        bad.write_text("---\ndoc_type: tickets\nproduct: AISIAM\n---\ninvalid", "utf-8")
        with pytest.raises(ValueError):
            validate_inbox(inbox)
        with pytest.raises(ValueError):
            sync()
        assert conn.execute("SELECT count(*) FROM files").fetchone()[0] == 3


def test_relocate_corpus_only_changes_abs_path(tmp_path, monkeypatch):
    old, new, inbox = (tmp_path / d for d in ("old", "new", "inbox"))
    inbox.mkdir()
    for root in (old, new):
        (root / "manual").mkdir(parents=True)
        (root / "manual" / "a.md").write_text("# Test\nalpha", encoding="utf-8")

    with closing(db.connect(":memory:")) as conn:
        db.init_db(conn)
        assert ingest(conn, old, inbox)["added"] == 1
        before = dict(conn.execute("SELECT * FROM files").fetchone())
        changes = conn.total_changes
        with monkeypatch.context() as patch:
            def unexpected_parse(*args):
                pytest.fail("unchanged file was reparsed")

            patch.setitem(PARSERS, ".md", unexpected_parse)
            stats = ingest(conn, new, inbox)
            assert stats["relocated"] == 1 and stats["updated"] == stats["removed"] == 0
            assert conn.total_changes == changes + 1
            expected = {**before, "abs_path": str(new / "manual" / "a.md")}
            assert dict(conn.execute("SELECT * FROM files").fetchone()) == expected
            assert ingest(conn, new, inbox)["relocated"] == 0

        # 内容变更与迁移同时发生时仍须重新解析，并保留强制重建入口。
        (old / "manual" / "a.md").write_text("# Test\nbeta", encoding="utf-8")
        stats = ingest(conn, old, inbox)
        assert stats["modified"] == 1 and stats["relocated"] == 0
        assert conn.execute("SELECT content FROM chunks").fetchone()[0] == "beta"
        assert ingest(conn, new, inbox, rebuild=True)["updated"] == 1
