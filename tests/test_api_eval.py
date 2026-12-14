import asyncio
from contextlib import closing

import httpx

from eval.health_check import archive, load_questions, stale
from eval.run_eval import evaluate
from src import db, rag_api
from src.retriever import Retriever


def test_offline_api_and_eval(tmp_path, monkeypatch):
    path = tmp_path / "local.sqlite"
    with closing(db.connect(path)) as conn:
        db.init_db(conn)
        with db.transaction(conn):
            conn.execute("""INSERT INTO files(rel_path,abs_path,file_type,doc_type,sha256,mtime,updated_at)
                            VALUES ('inbox://a.md','a','md','faq','demo',0,'today')""")
            db.insert_chunk(conn, 1, 0, "Redis", title_path="demo")
        item = dict(id="1", question="Redis", expected_sources=[
            {"rel_path": "inbox://a.md", "title_path": "demo"}], should_abstain=False, filters={})
        negative = dict(id="2", question="absent", expected_sources=[], should_abstain=True, filters={})
        questions = [item, negative]
        engine = Retriever(conn)
        assert not stale(conn, questions)
        stats = evaluate(engine, questions, "bm25", 5)
        assert stats["hit_at_k"] == stats["mrr"] == 1 and stats["false_match_rate"] == 0
        assert stats["accepted_hit_at_k"] == 1 and stats["high"] == 0
        assert not evaluate(engine, questions, "hybrid", 5)["available"]
        changed = dict(item, expected_sources=[{"rel_path": "inbox://a.md", "title_path": "missing"}])
        assert stale(conn, [changed]) == [changed]
        target = tmp_path / "questions.jsonl"
        archive([item, changed], [changed], target)
        assert load_questions(target) == [item]
        assert load_questions(next((tmp_path / "archived").iterdir())) == [changed]

    monkeypatch.setattr(rag_api, "get_retriever", lambda: Retriever(db.connect(path)))

    async def check():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=rag_api.app),
                                     base_url="http://test") as client:
            assert (await client.get("/v1/health")).json()["documents"] == 1
            assert (await client.get("/v1/sources")).json()["distribution"]["doc_type"] == {"faq": 1}
            result = (await client.post("/v1/search", json={"query": "Redis"})).json()
            assert result["degraded"] and result["confidence"] is None and result["hit_status"] == "low"
            invalid = await client.post("/v1/search", json={"query": "synthetic", "top_k": -1})
            assert invalid.status_code == 422 and "synthetic" not in invalid.text

    asyncio.run(check())
