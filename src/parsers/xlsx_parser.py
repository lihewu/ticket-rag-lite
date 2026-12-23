from pathlib import Path

from openpyxl import load_workbook

from src.parsers.common import Parsed, Chunk, TARGET, HARD, windows
from src.sanitizer import sanitize


def parse(path: Path, rel_path: str) -> Parsed:
    doc = Parsed()
    book = load_workbook(path, read_only=True, data_only=True, keep_links=False)
    try:
        for sheet in book:
            # 部分导出器把实际多行多列的工作表标成 A1。只读模式按 XML 实际范围迭代。
            sheet.reset_dimensions()
            title = sanitize(sheet.title)
            rows = [" | ".join("" if cell is None else str(cell).replace("\n", " ")
                               for cell in row).rstrip(" |")
                    for row in sheet.iter_rows(values_only=True)]
            values = doc.redact("\n".join(rows)).split("\n")
            populated = [(i, row) for i, row in enumerate(values, 1) if row.strip()]
            if not populated:
                continue
            first, header = populated[0]
            prefix = header + "\n"
            if len(prefix) >= HARD:
                raise ValueError("Excel 表头超过长度限制")
            body = ""
            start = end = first
            for index, line in populated[1:]:
                for _, _, part in windows(line, HARD - len(prefix)):
                    if body and len(prefix + body + "\n" + part) > TARGET:
                        doc.chunks.append(Chunk(prefix + body, title, f"Sheet:{title} Row {start}-{end}"))
                        body = ""
                    if not body:
                        start = index
                    body = (body + "\n" + part).lstrip("\n")
                    end = index
            doc.chunks.append(Chunk((prefix + body).rstrip(), title, f"Sheet:{title} Row {start}-{end}"))
    finally:
        book.close()
    return doc
