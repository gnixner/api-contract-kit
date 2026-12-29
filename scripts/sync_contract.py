"""Keep both standalone Python distributions byte-identical to the shared contract."""
import argparse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODULES = ("ack_contract.py", "ack_credentials.py")


def sync(check=True):
    for name in MODULES:
        content = (ROOT / "packages/contract" / name).read_bytes()
        for directory in ("skills/api-contract-kit/scripts", "server/registryd"):
            path = ROOT / directory / name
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
