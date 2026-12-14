"""按正文顺序读取段落和表格，图片仅解压到工程派生目录。"""
from pathlib import Path
import re

from docx import Document
from docx.text.paragraph import Paragraph
from docx.oxml.ns import qn

from src.config import ASSETS_DIR
from src.parsers.common import Parsed, split_lines


def parse(path: Path, rel_path: str, *, assets: Path = ASSETS_DIR) -> Parsed:
    source = Document(path)
    result = Parsed(stats={"toc": 0, "headings": 0, "media": 0})
    directory = assets / path.stem
    if not directory.resolve().is_relative_to(assets.resolve()):
        raise ValueError("图片输出路径无效")
    records = []
    media = {}
    for index, item in enumerate(source.iter_inner_content(), 1):
        level = None
        if isinstance(item, Paragraph):
            style = item.style.name.casefold()
            if re.fullmatch(r"toc\s*\d+|contents", style):
                result.stats["toc"] += 1
                continue
            heading = re.fullmatch(r"heading\s*(\d+)", style)
            if heading:
                level = int(heading[1])
                result.stats["headings"] += 1
            text = item.text
        else:
            text = "\n".join(" | ".join(c.text for c in row.cells) for row in item.rows)
        refs = []
        for image in item._element.xpath(".//a:blip"):
            rid = image.get(qn("r:embed"))
            if not rid:
                continue
            part = source.part.related_parts[rid]
            name = Path(str(part.partname)).name
            if not re.fullmatch(r"[\w.-]+\.(?:png|jpe?g|gif|bmp|webp)", name, re.I):
                continue
            media[name] = part
            refs.append(f"kb_assets://{path.stem}/{name}")
        records.append((index, level, text.replace("\r", "").replace("\n", "  "), refs))

    # 整篇处理跨段落的私钥块，再恢复 XML 块位置。
    raw = "\n".join(t for _, _, t, _ in records)
    cleaned = result.redact(raw).split("\n")
    stack = []
    buffer = []
    images = {}

    def flush():
        if buffer:
            title = " > ".join(t for _, t in stack)
            first, last = buffer[0][0], buffer[-1][0]
            by_index = dict(buffer)
            result.chunks.extend(split_lines(
                [by_index.get(i, "") for i in range(first, last + 1)], title, first, "Block ",
                lambda a, b: tuple(img for i in range(a, b + 1) for img in images.get(i, ())),
            ))
            buffer.clear()

    for (index, level, _, refs), text in zip(records, cleaned):
        if level and text.strip():
            flush()
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, text.strip()))
            text = ""
        images[index] = refs
        if text.strip() or refs:
            buffer.append((index, text or "[图片]"))
    flush()
    if media:
        directory.mkdir(parents=True, exist_ok=True)
        for name, part in media.items():
            output = directory / name
            if output.is_symlink():
                raise ValueError("图片路径不允许符号链接")
            if not output.exists() or output.read_bytes() != part.blob:
                output.write_bytes(part.blob)
    result.stats["media"] = len(media)
    return result
