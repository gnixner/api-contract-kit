"""Build an immutable local web-root snapshot. Never uploads or fetches anything."""
from argparse import ArgumentParser
from pathlib import Path
import json
import os
import stat
from zipfile import ZipFile, ZipInfo, ZIP_STORED
import sys
from tempfile import TemporaryDirectory


sys.dont_write_bytecode = True
import package_skill as pkg
from manage import digest, need, version, decode, ident
import profile_tool
import ack_contract as contract


def ordered_registry(doc):
    """Human-readable registry order; package bytes and JSON field semantics stay intact."""
    def entry(item):
        keys = ("name", "compatibleCore", "changes", "url", "sha256", "replacement", "reason")
        return {key: item[key] for key in (*keys, *sorted(set(item) - set(keys))) if key in item}

    def group(item):
        result = {"latest": item["latest"], "versions": {
            v: entry(item["versions"][v]) for v in sorted(item["versions"], key=version, reverse=True)
        }}
        result.update({key: item[key] for key in sorted(set(item) - set(result))})
        return result

    keys = ("schemaVersion", "name", "core", "profiles", "replacements", "archivedProfiles")
    result = {}
    for key in (*keys, *sorted(set(doc) - set(keys))):
        if key not in doc:
            continue
        if key == "core":
            result[key] = group(doc[key])
        elif key in ("profiles", "archivedProfiles"):
            result[key] = {name: group(doc[key][name]) for name in sorted(doc[key])}
        elif key == "replacements":
            result[key] = {name: entry(doc[key][name]) for name in sorted(doc[key])}
        else:
            result[key] = doc[key]
    return result


def write_once(file, content):
    file.parent.mkdir(exist_ok=True, parents=True)
    if file.exists():
        need(file.read_bytes() == content, "Refusing same-version change: " + file.name)
    else:
        file.write_bytes(content)


def add(group, v, entry):
    versions = group.setdefault("versions", {})
    need(versions.setdefault(v, entry) == entry, "Registry collision")
    group["latest"] = max(versions, key=version)


def verify(folder):
    values = {}
    for p in sorted(folder.rglob("*")):
        need(not p.is_symlink(), "No links in site")
        if p.is_file() and p != folder / "SHA256SUMS":
            values[p.relative_to(folder).as_posix()] = pkg.digest(p)
    expected = "".join(f"{sha}  {name}\n" for name, sha in values.items()).encode()
    return values, expected


def previous(site, folder):
    values, sums = verify(site)
    need(sums == (site / "SHA256SUMS").read_bytes(), "Invalid prior snapshot")
    doc = decode((site / "registry.json").read_bytes())
    need(doc["schemaVersion"] == 1 and doc["name"] == pkg.name, "Wrong registry")
    for group in (doc["core"], *doc["profiles"].values(), *doc.get("archivedProfiles", {}).values()):
        for entry in group["versions"].values():
            url = entry["url"]
            need(url in values and values[url] == entry["sha256"], "Invalid historical package")
            write_once(folder / url, (site / url).read_bytes())
    return doc


def deploy_zip(site, output):
    # Set Unix mode explicitly even when the archive is produced on Windows.
    files = sorted((p for p in site.rglob("*") if p.is_file()),
                   key=lambda p: (p.name == "registry.json", p.as_posix()))
    values, sums = verify(site)
    need((site / "SHA256SUMS").read_bytes() == sums, "Snapshot checksum mismatch")
    reg = decode((site / "registry.json").read_bytes())
    contract.check_metadata(reg, "registry")
    for group in (*reg["profiles"].values(), *reg.get("archivedProfiles", {}).values()):
        for entry in group["versions"].values():
            content = contract.unpack((site / entry["url"]).read_bytes())
            contract.check_disclosure(content, historical=True)
    urls = {e["url"]: e["sha256"] for group in
            (reg["core"], *reg["profiles"].values(), *reg.get("archivedProfiles", {}).values())
            for e in group["versions"].values()}
    need(values == {**urls, "registry.json": pkg.digest(site / "registry.json")}, "Unexpected site files")
    with ZipFile(output, "x", compression=ZIP_STORED) as z:
        folders = [site, *sorted(p for p in site.rglob("*") if p.is_dir())]
        for folder in folders:
            info = ZipInfo(folder.relative_to(site.parent).as_posix() + "/")
            info.create_system = 3
            info.external_attr = (0o40755 << 16) | 0x10
            z.writestr(info, b"")
        for path in files:
            info = ZipInfo(path.relative_to(site.parent).as_posix())
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            z.writestr(info, path.read_bytes())
    with ZipFile(output) as z:
        need(not z.testzip() and len(z.infolist()) == len(files) + len(folders), "Deployment ZIP damaged")
        for info, path in zip(z.infolist()[len(folders):], files):
            need(info.filename == path.relative_to(site.parent).as_posix()
                 and info.external_attr >> 16 == 0o100644 and z.read(info) == path.read_bytes(),
                 "Deployment ZIP differs from site")



def same_core_contents(rebuilt, published):
    """Compare source payload, excluding ZIP platform/compression metadata."""
    with ZipFile(rebuilt) as expected, ZipFile(published) as original:
        names = expected.namelist()
        old_names = original.namelist()
        if len(set(old_names)) != len(old_names) or sorted(names) != sorted(old_names):
            return False
        for name in names:
            before, after = original.getinfo(name), expected.getinfo(name)
            # Only regular files; size check also bounds reads of nested archives.
            if (before.is_dir() or stat.S_IFMT(before.external_attr >> 16) not in (0, stat.S_IFREG)
                    or before.file_size != after.file_size or original.read(name) != expected.read(name)):
                return False
        return True


def build(args):
    core = pkg.version
    release = pkg.out / core
    label = core
    if args.profile_zip or args.profile_dir:
        if args.profile_zip:
            blob = args.profile_zip.read_bytes()
            need(digest(blob) == args.sha256, "Profile ZIP 摘要不符")
            raw = pkg.manage.unpack(blob)
            meta = profile_tool.validate_files(raw, core)
            need(blob == profile_tool.archive(raw), "需要原始确定性 Profile ZIP")
        else:
            meta, raw = profile_tool.validate(args.profile_dir, core)
        profile, v = meta["id"], meta["version"]
        label += f"-{profile}-{v}"
    sites = pkg.out / "sites-kit"
    sites.mkdir(parents=True, exist_ok=True)
    dest = sites / label
    output = pkg.out / f"{pkg.name}-site-{label}.zip"
    need(not any(f.is_symlink() for f in (sites, dest, output, release)), "Refuse linked output")
    need(args.previous or not any(p.is_dir() and not p.name.startswith(".") and p != dest
                                  for p in sites.iterdir()), "Pass --previous pointing to the last site")
    with TemporaryDirectory(dir=sites, prefix=".site-") as tmp:
        site = Path(tmp) / "snapshot" / "skills" / pkg.name
        site.mkdir(parents=True)
        doc = previous(args.previous, site) if args.previous else {
            "name": pkg.name, "schemaVersion": 1, "core": {}, "profiles": {}}
        file = release / f"{pkg.name}-{core}.zip"
        if core in doc.get("core", {}).get("versions", {}):
            # Validate source payload, then restore the published ZIP byte for byte.
            old_core = site / doc["core"]["versions"][core]["url"]
            check = Path(tmp) / "core-check"
            check.mkdir()
            rebuilt = pkg.build(check, "", pkg.common)
            need(same_core_contents(rebuilt, old_core),
                 "Core source differs from published version. Bump VERSION.")
            write_once(file, old_core.read_bytes())
            write_once(release / "SHA256SUMS", f"{pkg.digest(file)}  {file.name}\n".encode())
        sha = pkg.digest(file)
        need(f"{sha}  {file.name}" in (release / "SHA256SUMS").read_text().splitlines(),
             "Check release digests")
        url = f"core/{core}/{file.name}"
        write_once(site / url, file.read_bytes())
        add(doc["core"], core, {"url": url, "sha256": sha})
        if args.profile_zip or args.profile_dir:
            need(profile not in doc.get("archivedProfiles", {}), "Archived id cannot be reused")
            archive_name = f"{profile}-{v}.zip"
            blob = profile_tool.archive(raw)
            url = f"profiles/{profile}/{v}/{archive_name}"
            write_once(site / url, blob)
            group = doc["profiles"].setdefault(profile, {})
            add(group, v, {"url": url, "sha256": digest(blob), "compatibleCore": meta["compatibleCore"],
                           "changes": meta.get("changes", []), "name": meta["name"]})
            # A display-name correction applies to the whole listing, never to archived ZIP bytes.
            for entry in group["versions"].values():
                entry["name"] = group["versions"][group["latest"]]["name"]
        if args.replacements:
            moves = decode(args.replacements.read_bytes())
            for old, move in moves.items():
                target = ident(move["replacement"])
                need(ident(old) != target and target in doc["profiles"] and target not in moves
                     and isinstance(move["reason"], str) and move["reason"].strip(),
                     "Replacement must point to an active profile with a reason")
                if old in doc["profiles"]:
                    doc.setdefault("archivedProfiles", {})[old] = doc["profiles"].pop(old)
                doc.setdefault("replacements", {})[old] = move
        for old, move in doc.get("replacements", {}).items():
            need(old not in doc["profiles"] and move["replacement"] in doc["profiles"],
                 "Invalid migration chain")
        (site / "registry.json").write_bytes((json.dumps(ordered_registry(doc), ensure_ascii=False, indent=2) + "\n").encode())
        _, sums = verify(site)
        (site / "SHA256SUMS").write_bytes(sums)
        candidate = Path(tmp) / "deploy.zip"
        deploy_zip(site, candidate)
        if output.exists():
            need(pkg.digest(candidate) == pkg.digest(output), "Deployment ZIP already differs")
        if dest.exists():
            old = dest / "skills" / pkg.name
            need(verify(old)[1] == sums == (old / "SHA256SUMS").read_bytes(),
                 "Site differs. Do not overwrite existing versions.")
        else:
            os.rename(Path(tmp) / "snapshot", dest)
        if not output.exists():
            os.link(candidate, output)
        write_once(output.with_name(output.name + ".sha256"),
                   f"{pkg.digest(output)}  {output.name}\n".encode())
        print("Deployment ZIP:", output, file=sys.stderr)
    print(dest / "skills" / pkg.name)


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--initial", action="store_true", help="New empty registry only")
    parser.add_argument("--replacements", type=Path, help="Explicit archived-to-active Profile mapping")
    mode.add_argument("--previous", type=Path, help="Prior directory containing registry.json")
    mode.add_argument("--previous-release", type=Path, help="Git release record for a trusted site ZIP")
    parser.add_argument("--previous-zip", type=Path, help="Original ZIP matching --previous-release")
    profile = parser.add_mutually_exclusive_group()
    profile.add_argument("--profile-dir", type=Path, help="Legacy offline fixture only")
    profile.add_argument("--profile-zip", type=Path, help="External validated Profile ZIP")
    parser.add_argument("--sha256", help="Required with --profile-zip")
    args = parser.parse_args()
    if bool(args.profile_zip) != bool(args.sha256):
        parser.error("--profile-zip 和 --sha256 必须同时提供")
    if bool(args.previous_release) != bool(args.previous_zip):
        parser.error("--previous-release and --previous-zip must be supplied together")
    if args.previous_release:
        from release_tool import baseline
        with baseline(args.previous_release, args.previous_zip) as site:
            args.previous = site
            build(args)
    else:
        build(args)
