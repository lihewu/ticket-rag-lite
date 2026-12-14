"""Markdown 层级、前置元数据、代码围栏和本地图片。"""
from pathlib import Path
import posixpath
import re
from urllib.parse import unquote

import yaml

from src.cleaner import clean_markdown, read_text
from src.parsers.common import Chunk, Parsed, HARD, MIN, TARGET, OVERLAP, windows

_FENCE = re.compile(r"^ {0,3}(\x60{3,}|~{3,})(.*)$")
_HEADING = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.+)$")
_IMAGE = re.compile(r"!\[[^\]\n]*\]\(([^)\n]+)\)")


def frontmatter(text: str) -> tuple[dict, int]:
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, 0
    for index, line in enumerate(lines[1:], 1):
        if line.strip() == "---":
            try:
                values = yaml.safe_load("\n".join(lines[1:index]))
            except yaml.YAMLError:
                raise ValueError("Frontmatter YAML 无效") from None
            if not isinstance(values, dict):
                raise ValueError("Frontmatter 应为字段映射")
            return values, index + 1
    raise ValueError("Frontmatter 未闭合")


def image_refs(text: str, rel_path: str) -> tuple[str, ...]:
    scheme, _, relative = rel_path.partition("://")
    result = []
    for target in _IMAGE.findall(text):
        name = unquote(target.strip().strip("<>")).replace("\\", "/")
        path = posixpath.normpath(posixpath.join(posixpath.dirname(relative), name))
        if ":" not in name and not path.startswith(("/", "../")) and path != "..":
            result.append(f"{scheme}://{path}")
    return tuple(result)


def split_code(lines: list[str], marker: str):
    block = "\n".join(lines)
    if len(block) <= HARD:
        yield block
        return
    # 超长围栏重建开闭标记，每一片重复首条代码行。
    first = lines[0] if len(lines[0]) <= HARD // 4 else marker
    body = lines[1:]
    closing = _FENCE.fullmatch(body[-1]) if body else None
    if closing and closing[1].startswith(marker) and not closing[2].strip():
        body = body[:-1]
    header = first + "\n"
    if len(body) > 1 and len(body[0]) <= HARD // 2:
        header += body[0] + "\n"
        body = body[1:]
    size = HARD - len(header) - len(marker) - 1
    for _, _, piece in windows("\n".join(body), size, OVERLAP):
        yield header + piece.rstrip("\n") + "\n" + marker


def parse(path: Path, rel_path: str) -> Parsed:
    return parse_markdown(read_text(path), rel_path)


def parse_markdown(text: str, rel_path: str = "corpus://document.md") -> Parsed:
    meta, offset = frontmatter(text)
    doc = Parsed(metadata=meta, stats={"headings": 0, "fences": 0})
    # 先整文脱敏，再按原始行号扫描。代码内部不做飞书反转义。
    lines = doc.redact("\n".join(text.splitlines()[offset:]), offset).split("\n")
    stack: list[tuple[int, str]] = []
    pending = []
    parent = None

    def flush():
        nonlocal parent
        if not pending:
            return
        titles = list(dict.fromkeys(p[0] for p in pending))
        title = " > ".join([*parent, " / ".join(titles)]).strip(" >")
        content = "\n\n".join(p[1] for p in pending)
        images = tuple(img for p in pending for img in p[4])
        doc.chunks.append(Chunk(content, title, f"L{pending[0][2]}-L{pending[-1][3]}", images))
        pending.clear()
        parent = None

    def add(body, begin, end, images=()):
        nonlocal parent
        if not body.strip():
            return
        names = [name for _, name in stack]
        group = (tuple(names[:-1]), stack[-1][0] if stack else 0)
        if pending:
            length = sum(len(p[1]) + 2 for p in pending)
            sibling = pending[-1][0] != (names[-1] if names else "")
            if (group != (parent, pending[-1][5]) or length + len(body) > TARGET
                    or (sibling and length - 2 >= MIN)):
                flush()
        parent = group[0]
        pending.append((names[-1] if names else "", body, begin + offset + 1,
                        end + offset + 1, images, group[1]))

    i = 0
    while i < len(lines):
        line = lines[i]
        heading = _HEADING.match(line)
        fence = _FENCE.match(line)
        if heading:
            level = len(heading[1])
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, clean_markdown(heading[2]).strip()))
            doc.stats["headings"] += 1
            i += 1
        elif fence:
            doc.stats["fences"] += 1
            begin = i
            i += 1
            while i < len(lines):
                close = _FENCE.match(lines[i])
                i += 1
                if close and close[1].startswith(fence[1]) and not close[2].strip():
                    break
            for piece in split_code(lines[begin:i], fence[1]):
                add(piece, begin, i - 1)
        else:
            begin = i
            while i < len(lines) and not _HEADING.match(lines[i]) and not _FENCE.match(lines[i]):
                i += 1
            prose = "\n".join(lines[begin:i])
            for a, b, piece in windows(prose, TARGET):
                body = clean_markdown(piece).strip("\n")
                add(body, begin + prose.count("\n", 0, a),
                    begin + prose.count("\n", 0, b - int(piece.endswith("\n"))),
                    image_refs(body, rel_path))
    flush()
    return doc
