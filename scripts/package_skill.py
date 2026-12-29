"""Build the standalone offline core from a reviewed allowlist. No installation steps."""
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from argparse import ArgumentParser
import os
import json
import sys
sys.dont_write_bytecode = True
import re
import posixpath
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

root = Path(__file__).resolve().parents[1]
name = "api-contract-kit"
skill = root / "skills" / name
out = root / "dist"
version = (skill / "VERSION").read_text().strip()
if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version) or (
    f'version: "{version}"' not in (skill / "SKILL.md").read_text(encoding="utf-8")
):
    raise ValueError("Check VERSION and SKILL.md")
sys.path.insert(0, str(skill / "scripts"))
import manage

# Generic exclusions only. Project-specific data is checked by the export boundary.
excluded = ("/Users/", "/home/", "127.0.0.1:", "http://" + "192.168.", "http://" + "10.")

common = {p: skill / p for p in (
    "scripts/ack_credentials.py", "scripts/ack_contract.py", "scripts/author.py", "references/author.md",
    "scripts/profile_tool.py", "scripts/core_tool.py", "references/consumer.md", "references/builder.md", "assets/consumer.md",
    "SKILL.md", "README.md", "references/management.md", "scripts/manage.py", "references/evidence-rules.md", "references/documentation-rules.md",
    "references/profile-spec.md", "references/review-checklist.md",
    "references/update-rules.md", "assets/api-document-template.md",
    "assets/review-report-template.md", "assets/profile-template.md",
)}
common.update({p: skill / p for p in (
    "VERSION", "CHANGELOG.md", "docs/installation.md", "docs/usage.md",
    "docs/prompts.md", "docs/smoke-test.md",
)})
def metadata(files):
    core = {p: digest(f) for p, f in files.items() if not p.startswith("profiles/")}
    groups = {}
    return json.dumps({"schemaVersion": 1, "files": core, "profiles": groups},
                      sort_keys=True, indent=2).encode()


def build(folder, suffix, files):
    target = folder / f"{name}-{version}{suffix}.zip"
    with ZipFile(target, "x") as z:
        for relative, src in sorted(files.items()):
            if src.is_symlink() or root not in src.resolve().parents:
                raise ValueError(relative)
            content = src.read_bytes()
            if not suffix and any(term.encode().lower() in content.lower() for term in excluded):
                raise ValueError(f"Project-specific text in {relative}")
            for link in re.findall(r'\]\(([^)]+)\)', content.decode("utf-8")) if relative.endswith(".md") else ():
                dest = posixpath.normpath(posixpath.join(posixpath.dirname(relative), link.split("#")[0]))
                if dest not in files:
                    raise ValueError(f"Missing reference: {relative} -> {link}")
            info = ZipInfo(f"{name}/{relative}")
            info.external_attr = 0o100644 << 16
            z.writestr(info, content, compress_type=ZIP_DEFLATED)
        manifest = ZipInfo(f"{name}/manifest.json")
        manifest.external_attr = 0o100644 << 16
        z.writestr(manifest, metadata(files), compress_type=ZIP_DEFLATED)
    with ZipFile(target) as z:
        if z.testzip() or sorted(z.namelist()) != sorted(f"{name}/{p}" for p in [*files, "manifest.json"]):
            raise ValueError(target.name)
        for relative, src in files.items():
            if z.read(f"{name}/{relative}") != src.read_bytes():
                raise ValueError(f"Content drift: {relative}")
    return target


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--candidate", action="store_true",
                        help="Create a separate content-addressed preview, never replace a version")
    args = parser.parse_args()
    out.mkdir(exist_ok=True)
    if out.is_symlink():
        raise ValueError("Refusing symlinked dist directory")
    # Archive and manifest must pass together before becoming visible.
    with TemporaryDirectory(dir=out, prefix=".build-") as work:
        stage = Path(work) / "bundle"
        stage.mkdir()
        targets = [build(stage, "", common)]
        manifest = stage / "SHA256SUMS"
        manifest.write_bytes("".join(f"{digest(p)}  {p.name}\n" for p in targets).encode("ascii"))
        label = f"{version}-preview-{digest(manifest)[:12]}" if args.candidate else version
        dest = out / label
        # Earlier packages used a flat dist layout. Do not silently reuse those numbers.
        if not args.candidate and any((out / p.name).exists() for p in targets):
            raise SystemExit("Legacy version already exists. Bump VERSION or use --candidate.")
        if dest.is_symlink():
            raise SystemExit("Refusing symlinked destination")
        if dest.exists():
            if (dest.is_dir() and sorted(p.name for p in dest.iterdir()) ==
                    sorted(p.name for p in stage.iterdir()) and all(
                        (dest / p.name).is_file() and not (dest / p.name).is_symlink()
                        and digest(dest / p.name) == digest(p) for p in stage.iterdir())):
                print(f"Identical, unchanged: {label}")
                return
            raise SystemExit("Different or incomplete bundle. Bump VERSION or use --candidate.")
        # Same filesystem, single rename. Concurrent nonempty publications cannot be replaced.
        os.rename(stage, dest)
        print(f"Verified: dist/{label}")


if __name__ == "__main__":
    main()
