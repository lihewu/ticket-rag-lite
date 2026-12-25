"""项目路径、运行参数和准入规则。离线测试及 BM25 不需要 API Key。"""
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
import math
import os
from pathlib import Path, PurePosixPath

from dotenv import dotenv_values
import yaml

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DB_PATH = PROJECT_ROOT / "kb.sqlite"
SCHEMA_PATH = PROJECT_ROOT / "src" / "schema.sql"
DICT_PATH = PROJECT_ROOT / "custom_dict.txt"
INBOX_DIR = PROJECT_ROOT / "kb_inbox"
ASSETS_DIR = PROJECT_ROOT / "kb_assets"
LOG_DIR = PROJECT_ROOT / "logs"
BACKUP_DIR = PROJECT_ROOT / "backups"
EVAL_DIR = PROJECT_ROOT / "eval"


def _relative(path: str | Path) -> str:
    return str(path).replace("\\", "/").rpartition("://")[-1].removeprefix("./")


@dataclass(frozen=True)
class Settings:
    corpus_root: Path
    embedding_base_url: str
    embedding_model: str
    embedding_timeout_seconds: float
    embedding_batch_size: int
    api_host: str
    api_port: int
    metadata: dict
    retrieval: dict
    ignore_patterns: tuple[str, ...]
    embedding_api_key: str = field(repr=False)
    ticket_hash_salt: str = field(default="", repr=False)
    feedback_token: str = field(default="", repr=False)
    http_write_enabled: bool = False
    mcp_write_enabled: bool = False

    def is_ignored(self, path: str | Path) -> bool:
        relative = _relative(path).casefold()
        parts = PurePosixPath(relative).parts
        for pattern in self.ignore_patterns:
            if pattern.endswith("/"):
                if pattern[:-1] in parts:
                    return True
            elif parts and fnmatchcase(relative if "/" in pattern else parts[-1], pattern):
                return True
        return False

    def resolve_metadata(self, rel_path: str, frontmatter: dict | None = None) -> dict:
        values = self.metadata["defaults"].copy()
        path = rel_path.replace("\\", "/")
        for rule in self.metadata["rules"]:
            pattern = rule["pattern"]
            # **/ 也匹配零层目录，例如 corpus://plain_acl.yml。
            if fnmatchcase(path, pattern) or fnmatchcase(path, pattern.replace("**/", "")):
                values.update({k: v for k, v in rule.items() if k != "pattern"})
                break
        values.update(frontmatter or {})
        for key, options in self.metadata["enums"].items():
            if values[key] not in options:
                raise ValueError(f"非法 {key}，允许值为 {options}")
        return values

    def top_n(self, top_k: int) -> int:
        recall = self.retrieval["recall"]
        return max(recall["min_top_n"], recall["top_k_multiplier"] * top_k)


def _validate_authority(config):
    """Validate the optional-but-required rerank section; invalid params fail closed at startup."""
    if not isinstance(config, dict):
        raise ValueError("缺少 authority_rerank 配置")
    if type(config.get("enabled")) is not bool:
        raise ValueError("authority_rerank.enabled 必须是布尔值")
    def factor(value, label):
        if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
            raise ValueError(f"authority_rerank.{label} 应为有限正数")
        return float(value)
    low = factor(config.get("min_authority_factor"), "min_authority_factor")
    high = factor(config.get("max_authority_factor"), "max_authority_factor")
    ratio = factor(config.get("relevance_window_ratio"), "relevance_window_ratio")
    if not low <= 1 <= high or not 0 < ratio <= 1:
        raise ValueError("authority_rerank 数值范围无效")
    for section, keys in (
        ("source_factors", ("S", "A", "B", "C", "D")),
        ("version_factors", ("exact", "neutral", "mismatch")),
        ("intent_factors", ("strong", "neutral", "mismatch")),
    ):
        table = config.get(section)
        if not isinstance(table, dict):
            raise ValueError(f"authority_rerank.{section} 必须是映射")
        for key in keys:
            factor(table.get(key), f"{section}.{key}")
        if any(k not in keys for k in table):
            raise ValueError(f"authority_rerank.{section} 含未知键")


def load_settings(env_path: Path | None = None) -> Settings:
    defaults = dotenv_values(PROJECT_ROOT / ".env.example", encoding="utf-8-sig")
    defaults["EMBEDDING_API_KEY"] = ""
    local = dotenv_values(PROJECT_ROOT / (env_path or ".env"), encoding="utf-8-sig")
    env = {**defaults, **local, **os.environ}
    batch = int(env["EMBEDDING_BATCH_SIZE"])
    timeout = float(env["EMBEDDING_TIMEOUT_SECONDS"])
    if not 1 <= batch <= 32 or not 0 < timeout < float("inf"):
        raise ValueError("Embedding batch 应为 1–32，超时应为有限正数")
    if env["API_HOST"] != "127.0.0.1" or int(env["API_PORT"]) != 8765:
        raise ValueError("HTTP 服务只允许绑定 127.0.0.1:8765")
    key = env["EMBEDDING_API_KEY"] or ""
    patterns = (PROJECT_ROOT / ".kbignore").read_text(encoding="utf-8-sig").splitlines()
    retrieval = yaml.safe_load((PROJECT_ROOT / "retrieval_config.yaml").read_text("utf-8-sig"))
    _validate_authority(retrieval.get("authority_rerank"))
    feedback = retrieval["feedback_rerank"]
    if feedback["enabled"]:
        keys = ("alpha", "neg_weight", "min_factor", "max_factor", "half_life_days")
        if (feedback["enabled"] is not True or type(feedback["min_samples"]) is not int
                or feedback["min_samples"] < 1
                or not all(type(feedback[k]) in (int, float) and math.isfinite(feedback[k])
                           and feedback[k] > 0 for k in keys)
                or not feedback["min_factor"] <= 1 <= feedback["max_factor"]):
            raise ValueError("反馈重排须先完成参数校准")
    return Settings(
        ticket_hash_salt=(env.get("TICKET_HASH_SALT") or "").strip(),
        feedback_token=(env.get("KB_FEEDBACK_TOKEN") or "").strip(),
        http_write_enabled=env.get("KB_HTTP_WRITE_ENABLED", "").lower() == "true",
        mcp_write_enabled=env.get("KB_MCP_WRITE_ENABLED", "").lower() == "true",
        corpus_root=(PROJECT_ROOT / env["CORPUS_ROOT"]).resolve(),
        embedding_base_url=env["EMBEDDING_BASE_URL"].rstrip("/"),
        embedding_model=env["EMBEDDING_MODEL"],
        embedding_timeout_seconds=timeout,
        embedding_batch_size=batch,
        api_host=env["API_HOST"],
        api_port=int(env["API_PORT"]),
        metadata=yaml.safe_load((PROJECT_ROOT / "metadata_rules.yaml").read_text("utf-8-sig")),
        retrieval=retrieval,
        ignore_patterns=tuple(p.strip().casefold() for p in patterns
                              if p.strip() and not p.lstrip().startswith("#")),
        embedding_api_key="" if key == "your_siliconflow_api_key_here" else key,
    )


settings = load_settings()
