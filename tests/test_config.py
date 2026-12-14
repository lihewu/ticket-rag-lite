from pathlib import Path

import pytest

from src.config import PROJECT_ROOT, load_settings, settings


def test_offline_config_and_cwd(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    env = tmp_path / "test.env"
    env.write_text("CORPUS_ROOT=demo\nEMBEDDING_API_KEY=synthetic_only\n", "utf-8-sig")
    monkeypatch.delenv("CORPUS_ROOT", raising=False)
    monkeypatch.delenv("EMBEDDING_API_KEY", raising=False)
    config = load_settings(env)
    assert config.corpus_root == PROJECT_ROOT / "demo"
    assert config.embedding_api_key == "synthetic_only"
    assert "synthetic_only" not in repr(config)
    assert load_settings(tmp_path / "absent").embedding_api_key == ""
    assert config.top_n(5) == 20 and config.top_n(10) == 30
    assert config.retrieval["chunking"]["hard_max"] == 1200


@pytest.mark.parametrize("batch", ["0", "33"])
def test_reject_out_of_range_batch(monkeypatch, batch):
    monkeypatch.setenv("EMBEDDING_BATCH_SIZE", batch)
    with pytest.raises(ValueError):
        load_settings()


@pytest.mark.parametrize("name", [
    r"a\部署资源系统命令.md", r"nested\plain_acl 1.yml", "inbox://TEMPLATE.md",
    "tickets/test.template.md", "archive.tar.gz", "a/b.VIZ", "mc",
    "codex_orchestrator", r"corpus://codex_orchestrator\a.md",
])
def test_ignored(name):
    assert settings.is_ignored(name)
    assert not settings.is_ignored(Path("archive") / "plain_acl.yml")
    assert not settings.is_ignored("scripts/run.sh")


def test_rules_and_enums():
    assert settings.resolve_metadata("corpus://plain_acl.yml")["doc_type"] == "config"
    assert settings.resolve_metadata(r"corpus://scripts\demo.sh")["doc_type"] == "script"
    path = "inbox://tickets/a.md"
    assert settings.resolve_metadata(path, {"component": "auth"})["doc_type"] == "ticket"
    for field in ("doc_type", "product"):
        with pytest.raises(ValueError, match=field):
            settings.resolve_metadata(path, {field: "invalid"})
