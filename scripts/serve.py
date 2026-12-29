"""Optional single-process composition of the registry and the site."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "site")]
from renderer import serve
from server.registryd.http import main


if __name__ == "__main__":
    main(serve)
