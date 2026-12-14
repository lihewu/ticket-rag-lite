from pathlib import Path
import sys

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if __package__ in (None, ""):
    sys.path.insert(0, str(PROJECT_ROOT))

from contextlib import closing
from datetime import datetime

from src import db
from src.config import BACKUP_DIR, DB_PATH


def backup(source=DB_PATH, root=BACKUP_DIR):
    if not source.is_file():
        raise FileNotFoundError("尚未建库")
    root.mkdir(parents=True, exist_ok=True)
    target = root / datetime.now().strftime("kb-%Y%m%d-%H%M%S-%f.sqlite")
    with closing(db.connect(source)) as src, closing(db.connect(target)) as dst:
        src.backup(dst)
        if dst.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise RuntimeError("备份完整性检查失败")
    return target


if __name__ == "__main__":
    print(backup())
