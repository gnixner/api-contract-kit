"""Keep both standalone Python distributions byte-identical to the shared contract."""
import argparse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "packages/contract/ack_contract.py"
TARGETS = (ROOT / "skills/api-contract-kit/scripts/ack_contract.py",
           ROOT / "server/registryd/ack_contract.py")


def sync(check=True):
    content = SOURCE.read_bytes()
    for path in TARGETS:
        if path.is_symlink():
            raise ValueError(f"禁止使用符号链接: {path}")
        if path.exists() and path.read_bytes() == content:
            continue
        if check:
            raise ValueError(f"契约副本不同步: {path}，请执行 scripts/sync_contract.py")
        path.write_bytes(content)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    sync(parser.parse_args().check)
