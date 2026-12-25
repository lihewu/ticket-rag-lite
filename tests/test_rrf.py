from contextlib import closing
from dataclasses import replace
import json

import httpx
import pytest

from src import db
from src.config import settings
from src.embedder import Embedder, EmbeddingUnavailable
from src.retriever import Retriever, rrf, status


def test_score_and_thresholds():
    config = settings.retrieval["rrf"]
    k = config["k"]
    assert rrf(1, 2) == pytest.approx(config["w_bm25"] / (k + 1) + config["w_vec"] / (k + 2))
    assert rrf(None, 3) == pytest.approx(config["w_vec"] / (k + 3))
    low = settings.retrieval["thresholds"]["t_low"]
    assert status(low, True) == "low"
    assert status(low - 1e-6, True) == "no_match"
    assert status(None, False) == "no_match"
    assert status(None, True) == "low"
    assert status(0.1, True) == "no_match"
    assert status(settings.retrieval["thresholds"]["t_high"], True) == "high"


def fake_client(handler, **kwargs):
    config = replace(settings, embedding_api_key="synthetic", embedding_base_url="https://example.invalid",
                     embedding_model="test", **kwargs)
    return Embedder(config, httpx.MockTransport(handler))


def prepare(conn):
    db.init_db(conn)
    with db.transaction(conn):
        for n, name in enumerate(("alpha", "beta"), 1):
            conn.execute(
                """INSERT INTO files(rel_path,abs_path,file_type,doc_type,sha256,mtime,updated_at)
                   VALUES (?,?,'md',?,'demo',0,'today')""",
                ("inbox://" + name, name, "faq" if n == 1 else "manual"))
            db.insert_chunk(conn, n, 0, name + " token=sample")
            db.insert_chunk(conn, n, 1, name + " token=sample")


def test_offline_and_sources():
    with closing(db.connect(":memory:")) as conn:
        prepare(conn)
        engine = Retriever(conn)
        offline = engine.search("alpha")
        assert offline["mode_used"] == "bm25" and offline["degraded"]
        assert offline["confidence"] is None and offline["hit_status"] == "low"
        assert not engine.search("alpha", mode="bm25")["degraded"]
        assert engine.search("？", mode="bm25")["hit_status"] == "no_match"
        assert engine.search("alpha", filters={"doc_type": ["manual"]})["results"] == []
        assert len(engine.sources()) == 2 and len(engine.section("inbox://alpha", 1)) == 2
        assert engine.section("inbox://beta", 1) == []
        with pytest.raises(ValueError):
            engine.search("x", filters={"bogus": 1})


def test_cache_and_reload(tmp_path):
    requests = []

    def handler(request):
        texts = json.loads(request.content)["input"]
        assert "sample" not in str(texts) and "private" not in str(texts)
        requests.append(texts)
        return httpx.Response(200, json={"data": [
            {"index": i, "embedding": [3, 0] if "alpha" in t else [0, 2]}
            for i, t in reversed(list(enumerate(texts)))]})

    embedder = fake_client(handler)
    path = tmp_path / "test.sqlite"
    with closing(db.connect(path)) as writer, closing(db.connect(path)) as reader:
        prepare(writer)
        assert embedder.populate(writer) == 2 and embedder.populate(writer) == 0
        engine = Retriever(reader, embedder)
        response = engine.search("alpha token=private")
        assert response["hit_status"] == "high" and response["confidence"] == pytest.approx(1)
        assert response["results"][0]["vector_rank"] == response["results"][0]["bm25_rank"] == 1
        assert engine.search("alpha token=sample", mode="vector")["confidence"] == pytest.approx(1)
        assert len(requests) == 2
        with db.transaction(writer):
            writer.execute("UPDATE files SET status='superseded' WHERE id=1")
        filtered = engine.search("alpha token=private")
        assert filtered["hit_status"] == "no_match" and filtered["confidence"] == 0
        assert all(r["source"] == "beta" for r in filtered["results"])
        assert len(engine.sources()) == 1
        with db.transaction(writer):
            writer.execute("UPDATE meta SET value='other' WHERE key='embedding_model'")
        with pytest.raises(ValueError, match="模型"):
            engine.search("alpha")


def test_retry_resume_and_query_timeout(monkeypatch):
    calls = []
    monkeypatch.setattr("src.embedder.time.sleep", lambda _: None)

    def handler(request):
        calls.append(1)
        if len(calls) in (1, 5):
            return httpx.Response(200, json={"data": [{"index": 0, "embedding": [1, 2]}]})
        if len(calls) > 5:
            raise httpx.ReadTimeout("simulated")
        return httpx.Response(429)

    client = fake_client(handler, embedding_batch_size=1)
    with closing(db.connect(":memory:")) as conn:
        prepare(conn)
        with pytest.raises(EmbeddingUnavailable):
            client.populate(conn)
        assert len(calls) == 4 and client.populate(conn) == 1
        res = Retriever(conn, client).search("alpha")
        assert len(calls) == 6 and res["degraded"] and res["confidence"] is None
        assert res["hit_status"] == "low"


@pytest.mark.parametrize("data", [[], [{"index": 0, "embedding": [0, 0]}],
                                   [{"index": 2, "embedding": [1, 2]}]])
def test_invalid_payload(data):
    client = fake_client(lambda req: httpx.Response(200, json={"data": data}))
    with pytest.raises(EmbeddingUnavailable):
        client.request(["synthetic"])


def test_embedding_request_uses_remote_redaction():
    def handler(request):
        sent = json.loads(request.content)["input"]
        assert len(sent) == 1
        for fragment in ("10.2.3.4", "sample", "example.invalid"):
            assert fragment not in sent[0]
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [3, 4]}]})

    client = fake_client(handler)
    client.request(["redis-cli -h 10.2.3.4 -p 6379 -a sample\nhttps://example.invalid/demo"])


def test_component_filter_is_case_insensitive():
    def handler(request):
        texts = json.loads(request.content)["input"]
        return httpx.Response(200, json={"data": [{"index": i, "embedding": [1, 0]} for i in range(len(texts))]})

    embedder = fake_client(handler)
    with closing(db.connect(":memory:")) as conn:
        db.init_db(conn)
        with db.transaction(conn):
            fid = conn.execute(
                """INSERT INTO files(rel_path,abs_path,file_type,doc_type,product,version,component,sha256,mtime,updated_at)
                   VALUES ('corpus://cdc.md','cdc.md','md','faq','AISIAM','all','CDC','s',0,'today')"""
            ).lastrowid
            db.insert_chunk(conn, fid, 0, "安全云盘分片上传配置")
        embedder.populate(conn)
        engine = Retriever(conn, embedder)
        for comp in ("cdc", "CDC", "Cdc"):
            res = engine.search("安全云盘", mode="hybrid", filters={"component": comp})
            assert len(res["results"]) == 1 and res["results"][0]["component"] == "CDC"
