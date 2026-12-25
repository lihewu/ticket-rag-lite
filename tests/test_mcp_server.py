import asyncio
from contextlib import closing
import json
from types import SimpleNamespace

import pytest

from src import db, mcp_server as mcp
from src.retriever import Retriever


def test_search_projection_and_verbose_on_wire(monkeypatch):
    core = dict(content="安装示例\n第二行", title_path="手册", source="demo.md", location="L1",
                rel_path="corpus://demo.md", chunk_id=7, product="demo", version="v1",
                doc_type="manual", component="", score=0.5, images=["corpus://图.png"])
    full = dict(hit_status="low", confidence=None, mode_used="bm25", degraded=True,
                applicability_summary={"reason": "示例"}, extra=True,
                results=[dict(core, authority_rerank={"factor": 1}, applicability={},
                              content_revision="r", knowledge_key="k", override_status="active",
                              bm25_rank=1, vector_rank=None, extra=True)])

    def search(query, top_k, mode, filters, *, scenario):
        assert (query, top_k, mode) == ("demo", 1, "hybrid")
        assert filters == dict(product="demo", version="v1", doc_type="manual", component=None)
        assert scenario == {"product": "demo"}
        return full

    monkeypatch.setattr(mcp, "search", search)
    args = dict(query="demo", top_k=1, product="demo", version="v1", doc_type="manual",
                scenario={"product": "demo"})
    compact = dict(hit_status="low", confidence=None, mode_used="bm25", degraded=True, results=[core])
    for options, expected in [({}, compact), ({"verbose": True}, full)]:
        result = asyncio.run(mcp.server.call_tool("search_kb", {**args, **options}))
        assert len(result.content) == 1
        assert result.content[0].text == json.dumps(expected, ensure_ascii=False, separators=(",", ":"))
        assert result.structured_content is None
    assert "extra" in full and "extra" in full["results"][0]


def test_empty_search(monkeypatch):
    empty = dict(hit_status="no_match", confidence=None, mode_used="bm25", degraded=False, results=[])
    monkeypatch.setattr(mcp, "search", lambda *a, **kw: dict(empty, applicability_summary={}))
    assert mcp.search_kb("demo", mode="bm25") == empty


def test_source_pagination_and_filters(monkeypatch):
    with closing(db.connect(":memory:")) as conn:
        db.init_db(conn)
        with db.transaction(conn):
            for i in reversed(range(23)):
                path = f"corpus://Demo_{i:02}.md"
                fid = conn.execute(
                    """INSERT INTO files(rel_path,abs_path,file_type,doc_type,version,sha256,mtime,updated_at)
                       VALUES (?,?,'md',?,?,'demo',0,'today')""",
                    (path, path, "manual" if i % 2 else "faq", "v1" if i < 20 else "v2")).lastrowid
                db.insert_chunk(conn, fid, 0, "demo")
        engine = Retriever(conn)
        monkeypatch.setattr(mcp, "get_retriever", lambda: engine)
        sources = engine.sources()
        assert len(sources) == 23
        assert mcp.list_sources() == sources[:20]
        assert mcp.list_sources(offset=20) == sources[20:]
        assert mcp.list_sources(offset=23) == []
        assert mcp.list_sources("manual", "v1", keyword="demo_1", limit=2, offset=1) == sources[13:16:2]
        assert mcp.list_sources(keyword="%") == []
        for args in ({"limit": 0}, {"limit": 101}, {"offset": -1}):
            with pytest.raises(ValueError):
                mcp.list_sources(**args)


def test_source_wire_format(monkeypatch):
    rows = [{"rel_path": "手册.md", "chunks": 2}, {"rel_path": "demo.md", "chunks": 1}]
    monkeypatch.setattr(mcp, "get_retriever", lambda: SimpleNamespace(sources=lambda *a, **kw: rows))
    result = asyncio.run(mcp.server.call_tool("list_sources", {}))
    assert result.structured_content == {"result": rows}
    assert [block.text for block in result.content] == [
        json.dumps(row, ensure_ascii=False, separators=(",", ":")) for row in rows
    ]


def test_section_compact_image_folding_and_budget(monkeypatch):
    long_alt = "图片展示的是安全云盘配置界面" + "说明" * 120
    sample_rows = [
        dict(chunk_id=10, title_path="配置类", location="L1-L10", rel_path="corpus://cdc.md",
             source="cdc.md", doc_type="faq", product="AISIAM", version="all", component="CDC",
             content=f"前文 ![{long_alt}](corpus://a.png)", images=["corpus://a.png"],
             knowledge_key="k1", content_revision="r1"),
        dict(chunk_id=11, title_path="上传类", location="L11-L20", rel_path="corpus://cdc.md",
             source="cdc.md", doc_type="faq", product="AISIAM", version="all", component="CDC",
             content="核心定位正文：" + "A" * 300, images=[],
             knowledge_key="k2", content_revision="r2"),
    ]
    monkeypatch.setattr(mcp, "get_retriever", lambda: SimpleNamespace(
        section=lambda rel, cid, w=1: sample_rows if cid == 11 else []))

    # 默认折叠长截图描述且输出紧凑 dict（不附带重复 structured_content）
    res = asyncio.run(mcp.server.call_tool("get_document_section", {"rel_path": "corpus://cdc.md", "chunk_id": 11}))
    assert res.structured_content is None
    payload = json.loads(res.content[0].text)
    assert payload["rel_path"] == "corpus://cdc.md" and payload["anchor_chunk_id"] == 11
    assert "knowledge_key" not in payload["chunks"][0]
    assert "images" in payload["chunks"][0] and "images" not in payload["chunks"][1]
    assert "图片描述已折叠" in payload["chunks"][0]["content"]
    assert len(payload["chunks"][0]["content"]) < len(sample_rows[0]["content"])

    # include_images=True 保留完整截图描述
    full_payload = mcp.get_document_section("corpus://cdc.md", 11, include_images=True)
    assert long_alt in full_payload["chunks"][0]["content"]

    # max_chars 预算优先保留锚点完整，裁剪外围片段
    tight = mcp.get_document_section("corpus://cdc.md", 11, max_chars=400)
    assert tight["chunks"][1]["content"] == sample_rows[1]["content"]
    assert "已截断" in tight["chunks"][0]["content"] or len(tight["chunks"][0]["content"]) <= 200

    # 空结果返回紧凑空壳
    empty = mcp.get_document_section("corpus://cdc.md", 999)
    assert empty == {"rel_path": "corpus://cdc.md", "anchor_chunk_id": 999, "chunks": []}


def test_mcp_tools_run_concurrently_without_head_of_line_blocking(monkeypatch):
    import time

    def slow_search(*args, **kwargs):
        time.sleep(0.25)
        return dict(hit_status="no_match", confidence=None, mode_used="bm25", degraded=False, results=[])

    monkeypatch.setattr(mcp, "search", slow_search)
    monkeypatch.setattr(mcp, "get_retriever", lambda: SimpleNamespace(section=lambda *a, **kw: []))

    async def run():
        t0 = time.perf_counter()
        t_sec = None

        async def call_sec():
            nonlocal t_sec
            await asyncio.sleep(0.02)
            s0 = time.perf_counter()
            await mcp.server.call_tool("get_document_section", {"rel_path": "corpus://x.md", "chunk_id": 1})
            t_sec = time.perf_counter() - s0

        await asyncio.gather(
            mcp.server.call_tool("search_kb", {"query": "slow"}),
            call_sec(),
        )
        return time.perf_counter() - t0, t_sec

    total, sec_elapsed = asyncio.run(run())
    assert sec_elapsed is not None and sec_elapsed < 0.15
    assert total >= 0.24
