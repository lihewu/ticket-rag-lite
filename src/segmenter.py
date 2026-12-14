"""共用的文本预处理、jieba 分词及 FTS5 查询表达式。"""
from collections.abc import Iterable
from functools import lru_cache
import re

import jieba

from src.cleaner import clean_markdown
from src.config import DICT_PATH
from src.sanitizer import MASK, sanitize

_STOP_WORDS = frozenset("的 了 是 在 和 与 或 就 都 吗 呢 啊 吧 我 你 他 这个 那个 一个 请问 请 什么 怎么 如何 为什么 一直 大概".split())
# ASCII 标识符独立保留，避免 jieba 拆掉 - / _ 或将版本号拆成多个 OR 条件。
_IDENTIFIER = re.compile(r"[a-zA-Z0-9]+(?:[_.-][a-zA-Z0-9]+)*")


@lru_cache(maxsize=1)
def _tokenizer() -> jieba.Tokenizer:
    tokenizer = jieba.Tokenizer()
    tokenizer.load_userdict(str(DICT_PATH))
    return tokenizer


def _useful(token: str) -> bool:
    return token not in _STOP_WORDS and any(char.isalnum() for char in token)


def tokenize(text: str) -> list[str]:
    """入库和查询两侧均调用此函数，脱敏占位符不参与打分。"""
    text = sanitize(clean_markdown(text)).replace(MASK, " ").replace("\x00", " ")
    tokens = []
    start = 0
    for match in _IDENTIFIER.finditer(text):
        tokens.extend(_tokenizer().cut(text[start:match.start()]))
        tokens.append(match[0])
        start = match.end()
    tokens.extend(_tokenizer().cut(text[start:]))
    return [token for token in tokens if _useful(token)]


def segment(text: str) -> str:
    return " ".join(tokenize(text))


def safe_match_expr(tokens: Iterable[str]) -> str:
    """返回空串时调用方跳过 BM25。仅作为 MATCH ? 参数传入 SQLite。"""
    terms = (token.replace("\x00", " ").strip() for token in tokens)
    return " OR ".join('"' + term.replace('"', '""') + '"' for term in terms if _useful(term))
