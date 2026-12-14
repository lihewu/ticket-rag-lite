"""仅接纳建表和诊断查询。匹配前屏蔽字面量及注释中的 SQL 示例。"""
from pathlib import Path
import re

from src.cleaner import read_text
from src.parsers.common import Parsed, split_lines

_INERT = re.compile(r'''--[^\n]*|#[^\n]*|/\*.*?\*/|'(?:''|\\.|[^'\\])*'|"(?:\\.|[^"\\])*"''', re.S)
_QUERY = re.compile(r"(?:^|;)\s*(?:create\s+(?:temporary\s+)?table|select|show|explain|describe)\b", re.I)


def parse(path: Path, rel_path: str) -> Parsed:
    doc = Parsed()
    source = read_text(path)
    if _QUERY.search(_INERT.sub(" ", source)):
        doc.chunks.extend(split_lines(doc.redact(source).splitlines(), path.stem, 1))
    return doc
