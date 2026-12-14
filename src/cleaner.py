"""飞书导出文本清洗。代码区只统一换行，不解释反斜杠。"""
from pathlib import Path
import re

_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_INLINE = re.compile(r"(?<!`)(`+)(?!`).*?(?<!`)\1(?!`)", re.DOTALL)
_ESCAPE = re.compile(r"\\([._&+*\-])")
_EMPTY_BOLD = re.compile(r"(?<![\\*])\*{4}(?!\*)")


def read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:
        return path.read_text(encoding="gb18030")


def _prose(text: str) -> str:
    return _ESCAPE.sub(r"\1", _EMPTY_BOLD.sub("", text))


def _paragraph(text: str) -> str:
    pieces = []
    start = 0
    for code in _INLINE.finditer(text):
        pieces.extend((_prose(text[start:code.start()]), code.group()))
        start = code.end()
    pieces.append(_prose(text[start:]))
    return "".join(pieces)


def clean_markdown(text: str) -> str:
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    result: list[str] = []
    paragraph: list[str] = []
    fence = ""

    def blank_line() -> None:
        if not result or result[-1] != "":
            result.append("")

    def flush() -> None:
        if paragraph:
            for line in _paragraph("\n".join(paragraph)).split("\n"):
                if line.strip():
                    result.append(line)
                else:
                    blank_line()
            paragraph.clear()

    for line in lines:
        marker = _FENCE.match(line)
        if fence:
            result.append(line)
            if marker and marker[1].startswith(fence) and not marker[2].strip():
                fence = ""
        elif marker:
            flush()
            fence = marker[1]
            result.append(line)
        elif not line.strip():
            flush()
            blank_line()
        else:
            paragraph.append(line)
    flush()
    return "\n".join(result)
