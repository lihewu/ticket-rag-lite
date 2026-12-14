from pathlib import Path
import re

from src.parsers.common import Parsed, split_lines

_STEP = re.compile(r"^\s*(?:function\s+([\w-]+)|([\w-]+)\s*\(\s*\)|"
                   r"#\s*((?:步骤|step\s*|\d+[.、)]|第.+步).*))", re.I)


def parse(path: Path, rel_path: str) -> Parsed:
    doc = Parsed()
    lines = doc.lines(path)
    start, title = 0, path.stem
    for index, line in enumerate(lines):
        match = _STEP.match(line)
        if match:
            doc.chunks.extend(split_lines(lines[start:index], title, start + 1))
            start = index
            title = next(group for group in match.groups() if group)
    doc.chunks.extend(split_lines(lines[start:], title, start + 1))
    return doc
