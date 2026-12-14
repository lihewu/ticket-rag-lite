from pathlib import Path
import sys

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if __package__ in (None, ""):
    sys.path.insert(0, str(PROJECT_ROOT))

from src.ingest import validate_inbox


if __name__ == "__main__":
    print("Validated:", validate_inbox())
