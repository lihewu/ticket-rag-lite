"""格式解析的共同结果。位置和图片跟随文本块，标题路径单独存放。"""
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from src.cleaner import read_text
from src.config import settings
from src.sanitizer import sanitize

LIMITS = settings.retrieval["chunking"]
MIN = LIMITS["target_min"]
TARGET = LIMITS["target_max"]
HARD = min(1200, LIMITS["hard_max"])
OVERLAP = LIMITS["overlap"]


@dataclass
class Chunk:
    content: str
    title_path: str
    location: str
    images: tuple[str, ...] = ()


@dataclass
class Parsed:
    chunks: list[Chunk] = field(default_factory=list)
    metadata: dict = field(default_factory=dict)
    stats: dict = field(default_factory=dict)
    hits: list[tuple[int, str]] = field(default_factory=list)

    def redact(self, text: str, offset: int = 0) -> str:
        return sanitize(text, on_hit=lambda n, kind: self.hits.append((n + offset, kind)))

    def lines(self, path: Path) -> list[str]:
        return self.redact(read_text(path)).splitlines()


def windows(text: str, size: int, overlap: int = 0):
    """优先按行换块。单行超限才按字符拆，短尾行不会导致原地循环。"""
    if size <= 0 or not 0 <= overlap < size:
        raise ValueError("分块长度或重叠参数无效")
    start = 0
    while start < len(text):
        end = min(start + size, len(text))
        if end < len(text):
            boundary = text.rfind("\n", start, end)
            if boundary >= 0:
                end = boundary + 1
        yield start, end, text[start:end]
        if end == len(text):
            break
        if not overlap or text[end - 1] != "\n":
            # 只有单行自身比可用空间长时才允许从行中截断。
            start = end
            continue
        # 从完整行中选接近 overlap 的后缀，并为下一条新行留出空间。
        newline = text.find("\n", end)
        next_end = len(text) if newline == -1 else newline + 1
        lower = max(start + 1, next_end - size, end - 2 * overlap)
        candidates = [i + 1 for i in range(lower - 1, end) if text[i] == "\n"]
        start = min(candidates, key=lambda i: abs(end - i - overlap), default=end)


def split_lines(lines: list[str], title: str, start: int, label: str = "L",
                pictures: Callable[[int, int], tuple] | None = None) -> list[Chunk]:
    text = "\n".join(lines)
    result = []
    for a, b, piece in windows(text, TARGET):
        first = start + text.count("\n", 0, a)
        last = start + text.count("\n", 0, b - int(piece.endswith("\n")))
        images = pictures(first, last) if pictures else ()
        if piece.strip() or images:
            result.append(Chunk(piece.strip("\n"), title, f"{label}{first}-{label}{last}", images))
    return result
