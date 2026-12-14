import pytest

from src.sanitizer import MASK, review_options, sanitize, sanitize_query


@pytest.mark.parametrize("text", [
    "ftp://dummy:sample@host/dir",
    "https://dummy:sample@host:8443/path?token=sample",
    "mysql://dummy:sample%40@host/db",
    "--password=sample", "--password 'quoted sample'",
    "export db_password='space sample'", "DB_PASSWORD=sample",
    "dbPassword=sample", "请检查password=sample", r"api\_key=sample",
    "pwd=sample", "api_key: sample", "token=sample", "secret: sample",
    "accessKey: sample", "AccessKeyId=sample", "secretKey: sample",
    '{"password":"sample", "api_key": "space sample"}',
    "Authorization: Bearer sample",
    "mysql -u 'sample' -p 'space sample'", "mysql -usample -psample",
    'mysql -u"sample" -p"space sample"', "mysql -p=sample", "mysql -p -u sample", "mysql -p123sample",
    "mysql -u sample \\\n -p sample", "curl -u dummy:sample https://host",
    "curl --user dummy:sample", "docker login -u sample -p sample",
    "ssh host 'mysql -u dummy -p sample'", "docker exec app mysql -psample",
    "mysql -p \\\n sample", "curl -u \\\n 'dummy:sample'", "--password=123,sample",
    "mysql --password \\\n 'space sample'",
    "unknown -p sample", "mkdir -p a && mysql -p sample",
    "-----BEGIN PRIVATE KEY-----\nsample\n-----END PRIVATE KEY-----",
    "-----BEGIN RSA PRIVATE KEY-----\nsample\n-----END RSA PRIVATE KEY-----",
    "-----BEGIN OPENSSH PRIVATE KEY-----\nsample",
])
def test_ingest_and_query(text, capsys):
    result = sanitize(text)
    assert result == sanitize_query(text) == sanitize(result)
    assert "sample" not in result and MASK in result
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize("text", [
    "ssh -p 2222 host", "ssh -p2222 host", "redis-cli -p 6379",
    "docker run -p 80:8080 demo", "mkdir -p /tmp/path", "cp -p a b",
    "ps -p 123", "set -u\nnext", "sort -u | head",
])
def test_non_credentials(text):
    assert sanitize(text) == text


def test_audit_has_only_locations_and_categories():
    text = "set -u\ncurl -u sample\nssh -p 2222 host\nmysql -p 1234"
    rows = review_options(text)
    assert [(r.line, r.category) for r in rows] == [
        (1, "普通选项"), (2, "用户或认证信息"), (3, "端口"), (4, "密码或待确认"),
    ]
    assert all(s not in repr(rows) for s in ("sample", "2222", "1234"))
    hits = []
    result = sanitize(text, on_hit=lambda n, kind: hits.append((n, kind)))
    assert hits == [(2, "option"), (4, "option")]
    assert "2222" in result and "1234" not in result

def test_local_review_excludes_ignored_files_and_preserves_checks(tmp_path, monkeypatch):
    from dataclasses import replace
    from src import sanitizer

    monkeypatch.setattr(sanitizer, "settings", replace(sanitizer.settings, corpus_root=tmp_path))
    monkeypatch.setattr(sanitizer, "LOG_DIR", tmp_path / "logs")
    (tmp_path / "a.sh").write_text("curl -u sample\n", "utf-8")
    ignored = tmp_path / "codex_orchestrator"
    ignored.mkdir()
    (ignored / "b.sh").write_text("mysql -p sample", "utf-8")
    report = sanitizer.write_review()
    rows = report.read_text("utf-8")
    assert "sample" not in rows and "b.sh" not in rows and "a.sh L1" in rows
    with pytest.raises(FileExistsError):
        sanitizer.write_review()
