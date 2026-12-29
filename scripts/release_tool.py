"""Offline release records, trusted baseline restoration and explicit dist cleanup."""
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

import package_skill as pkg
from manage import need

from ack_contract import sha, inspect_archive, load_record, verify_record


@contextmanager
def baseline(record, archive):
    _, files = verify_record(record, archive)
    with TemporaryDirectory(prefix="api-kit-baseline-") as tmp:
        site = Path(tmp) / pkg.name
        for name, data in files.items():
            path = site / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        yield site


def create_record(args):
    reg, files = inspect_archive(args.archive)
    need(re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", args.id), "Invalid release ID")
    commit = None if args.legacy else subprocess.check_output(
        ["git", "rev-parse", args.source_commit + "^{commit}"], cwd=pkg.root, text=True).strip()
    need(commit is None or re.fullmatch(r"[0-9a-f]{40}", commit), "Expected source commit")
    prior = load_record(args.previous_record) if args.previous_record else None
    if prior:
        need(prior["id"] != args.id, "Release cannot be its own predecessor")
        need(all(name in files and sha(files[name]) == digest for name, digest in prior["packages"].items()),
             "Published history was removed or changed")
    doc = {"schemaVersion": 1, "id": args.id, "sourceCommit": commit,
           "sourceStatus": "legacy-unmapped" if args.legacy else "mapped",
           "previousRelease": prior["id"] if prior else None,
           "coreVersion": reg["core"]["latest"],
           "profiles": {name: group["latest"] for name, group in sorted(reg["profiles"].items())},
           "archive": {"filename": args.archive.name, "sha256": sha(args.archive.read_bytes())},
           "registrySha256": sha(files["registry.json"]),
           "packages": {name: sha(data) for name, data in sorted(files.items())
                        if name not in ("registry.json", "SHA256SUMS")},
           "deployment": {"status": "built", "verifiedAt": None}}
    output = pkg.root / "releases" / (args.id + ".json")
    output.parent.mkdir(exist_ok=True)
    with output.open("x", encoding="utf8") as f:
        f.write(json.dumps(doc, ensure_ascii=False, indent=2) + "\n")
    print(output)


def tree_files(folder):
    need(folder.is_dir() and not folder.is_symlink(), "Expected regular directory")
    result = {}
    for p in folder.rglob("*"):
        need(not p.is_symlink() and (p.is_file() or p.is_dir()), "No links or special files")
        if p.is_file():
            result[p.relative_to(folder).as_posix()] = sha(p.read_bytes())
    return result


def clean(args):
    dist = pkg.out
    tree_files(dist)  # Reject links before printing or deleting anything.
    need(not any(p.is_dir() and p.name.startswith((".build-", ".site-")) for p in dist.rglob("*")),
         "Build staging detected. Stop concurrent builds and inspect interrupted staging before cleanup.")
    if args.all:
        need(args.backup_dir is not None, "--all requires an independent --backup-dir")
        backup = args.backup_dir.resolve()
        need(backup != dist.resolve() and dist.resolve() not in backup.parents
             and backup not in dist.resolve().parents, "Backup must be outside dist, not an ancestor")
        originals = tree_files(dist)
        saved = tree_files(backup)
        need(all(saved.get(k) == v for k, v in originals.items()), "Backup is incomplete or differs")
        targets = list(dist.iterdir())
    else:
        targets = [p for p in dist.iterdir() if p.is_dir() and (
            re.fullmatch(r"\d+\.\d+\.\d+-preview-[0-9a-f]{12}", p.name)
            or p.name in ("sites-kit", "release-baselines"))]
    for p in sorted(targets):
        print(("REMOVE " if args.apply else "WOULD REMOVE ") + str(p))
        if args.apply:
            shutil.rmtree(p) if p.is_dir() else p.unlink()
    print("Release ZIPs and unrelated files are retained." if not args.all else "Full backup verified.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("record")
    p.add_argument("--id", required=True)
    p.add_argument("--archive", type=Path, required=True)
    source = p.add_mutually_exclusive_group(required=True)
    source.add_argument("--source-commit")
    source.add_argument("--legacy", action="store_true", help="Historical archive with unknown source commit")
    p.add_argument("--previous-record", type=Path)
    for name in ("verify", "restore", "confirm"):
        p = sub.add_parser(name)
        p.add_argument("--record", type=Path, required=True)
        p.add_argument("--archive", type=Path, required=True)
        if name == "restore":
            p.add_argument("--destination", type=Path, required=True)
        if name == "confirm":
            p.add_argument("--base-url", required=True)
    p = sub.add_parser("clean")
    p.add_argument("--apply", action="store_true")
    p.add_argument("--all", action="store_true")
    p.add_argument("--backup-dir", type=Path)
    args = parser.parse_args()
    if args.command == "record":
        create_record(args)
    elif args.command == "clean":
        clean(args)
    else:
        doc, files = verify_record(args.record, args.archive)
        if args.command == "restore":
            need(not args.destination.exists() and not args.destination.is_symlink(), "Destination exists")
            with baseline(args.record, args.archive) as site:
                shutil.copytree(site, args.destination)
        elif args.command == "confirm":
            # curl without -L rejects redirected content by the subsequent exact-byte check.
            url = urlsplit(args.base_url)
            need(url.scheme == "https" and url.netloc and not url.username and not url.password
                 and not url.query and not url.fragment, "Expected credential-free HTTPS static base URL")
            with TemporaryDirectory() as tmp:
                target = Path(tmp) / "download"
                for name, expected in sorted(files.items()):
                    response = subprocess.run(["curl", "--fail", "--silent", "--show-error", "--connect-timeout", "15",
                                    "--max-time", "90", args.base_url.rstrip("/") + "/" + name,
                                    "-o", str(target), "--write-out", "%{http_code}"],
                                              check=True, capture_output=True, text=True)
                    need(response.stdout == "200", "Expected HTTP 200: " + name)
                    need(target.read_bytes() == expected, "Remote file differs: " + name)
                    print("OK " + name)
            doc["deployment"] = {"status": "verified", "baseUrl": args.base_url.rstrip("/"),
                                 "verifiedAt": datetime.now(timezone.utc).isoformat(),
                                 "method": "HTTPS byte comparison of all site files"}
            args.record.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
        print("Verified " + doc["id"])


if __name__ == "__main__":
    main()
