from pathlib import Path

from src.parsers.common import Chunk, Parsed


def parse(path: Path, rel_path: str) -> Parsed:
    doc = Parsed()
    lines = doc.lines(path)
    if lines:
        doc.chunks.append(Chunk("\n".join(lines), path.stem, f"L1-L{len(lines)}"))
    return doc
