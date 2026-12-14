from contextlib import closing

from src.db import connect, init_db, transaction
from src.segmenter import safe_match_expr, segment, tokenize


def test_shared_tokens_and_dictionary():
    text = r"请问 统一门户 运维网关 AISIAM iam\_imc z4aweb-airobot V6\.0\.11 token=sample"
    tokens = tokenize(text)
    assert tokens == ["统一门户", "运维网关", "AISIAM", "iam_imc", "z4aweb-airobot", "V6.0.11", "token"]
    assert segment(text) == " ".join(tokens)


def test_empty_query_and_quoting():
    assert safe_match_expr(tokenize("的 了 是 呢 请问 ！？...\x00")) == ""
    assert safe_match_expr([" ", "*", "-", "的"]) == ""
    assert safe_match_expr(['a"b', "OR", "NOT", "x*"]) == '"a""b" OR "OR" OR "NOT" OR "x*"'


def test_fts_queries():
    with closing(connect(":memory:")) as conn:
        init_db(conn)
        with transaction(conn):
            conn.execute("INSERT INTO chunks_fts VALUES (?, ?)",
                         ("登录", segment("iam_imc z4aweb-airobot V6.0.11 login-500")))
        def hits(tokens):
            expr = safe_match_expr(tokens)
            return conn.execute("SELECT count(*) FROM chunks_fts WHERE chunks_fts MATCH ?",
                                (expr,)).fetchone()[0] if expr else 0

        assert hits(tokenize("登录 页面 一直 转圈 进不去 大概 什么 原因")) == 1
        for term in ["iam_imc", "z4aweb-airobot", "V6.0.11", "login-500"]:
            assert hits(tokenize(term)) == 1
        assert hits(["iam", "airobot", "V6.0.10"]) == 0
        for term in ["报错 (500)", "foo:bar", "it's", "", "x*", "NEAR(a b)", "^abc",
                     'x" OR "登录', "AND", "a\x00b"]:
            assert hits([term]) == 0
