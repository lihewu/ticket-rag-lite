from pathlib import Path
import sys

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if __package__ in (None, ""):
    sys.path.insert(0, str(PROJECT_ROOT))

from src.config import ASSETS_DIR, settings
from src.ingest import scan
from src.parsers import PARSERS
from src.parsers.common import HARD


def verify():
    counters = dict(headings=0, fences=0, md_images=0, toc=0, media=0, sql=0, scripts=0)
    for rel, path in scan(settings.corpus_root, "corpus"):
        ext = path.suffix.lower()
        doc = PARSERS[ext](path, rel)
        if ext == ".md":
            for key in ("headings", "fences"):
                counters[key] += doc.stats[key]
            if any(len(chunk.content) > HARD for chunk in doc.chunks):
                raise ValueError("Markdown 块超限")
        elif ext == ".docx":
            for key in ("toc", "media"):
                counters[key] += doc.stats[key]
        elif ext == ".sql":
            counters["sql"] += bool(doc.chunks)
        elif ext == ".sh":
            counters["scripts"] += 1
        for chunk in doc.chunks:
            for image in chunk.images:
                scheme, name = image.split("://", 1)
                root = {"kb_assets": ASSETS_DIR, "corpus": settings.corpus_root}[scheme]
                if not (root / name).is_file():
                    raise ValueError("图片引用无法定位")
                counters["md_images"] += scheme == "corpus"
    print(counters)
    if counters != dict(headings=375, fences=458, md_images=246, toc=67, media=179, sql=0, scripts=5):
        raise ValueError("语料与封版基线不一致，需检查新增或缺失文件")


if __name__ == "__main__":
    verify()
