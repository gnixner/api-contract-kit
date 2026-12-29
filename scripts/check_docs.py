"""Check local Markdown, packaged references and release instructions. Offline by design."""
import argparse
import json
import posixpath
import re
import sys
import unicodedata
from pathlib import Path
from urllib.parse import unquote
from zipfile import ZipFile

sys.dont_write_bytecode = True
import package_skill as pkg
from profile_tool import SOURCE_FILES, feature_summary
from manage import need, decode
from build_site import verify


def markdown_lines(content):
    """Yield prose with original line numbers, excluding fenced and inline code."""
    fence = ""
    for number, text in enumerate(content.decode("utf8").splitlines(), 1):
        marker = re.match(r"^ {0,3}(\x60{3,}|~{3,})(.*)$", text)
        if fence:
            if marker and marker[1].startswith(fence) and not marker[2].strip():
                fence = ""
            continue
        if marker:
            fence = marker[1]
            continue
        yield number, re.sub(r"(\x60+).*?\1", "", text)


def anchors(lines):
    used = set()
    for _, text in lines:
        heading = re.match(r"^ {0,3}#{1,6}\s+(.+?)\s*$", text)
        if not heading:
            continue
        title = re.sub(r"\s+#+$", "", heading[1])
        title = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", title)
        slug = "".join(c for c in title.lower() if c in "-_ " or unicodedata.category(c)[0] in "LMN")
        slug = slug.strip().replace(" ", "-")
        key = slug
        suffix = 1
        while key in used:
            key = f"{slug}-{suffix}"
            suffix += 1
        used.add(key)
    return used


def references(entries):
    pages = {path: list(markdown_lines(content)) for path, content in entries.items() if path.endswith(".md")}
    headings = {path: anchors(lines) for path, lines in pages.items()}
    for path, lines in pages.items():
        for number, text in lines:
            for target in re.findall(r"\]\(([^)]+)\)", text):
                ref, _, fragment = target.partition("#")
                if ref.startswith(("https://", "http://", "mailto:")):
                    continue
                dest = posixpath.normpath(posixpath.join(posixpath.dirname(path), unquote(ref))) if ref else path
                error = f"{path}:{number} missing {target}"
                need(dest in entries, error)
                if fragment and dest in pages:
                    need(unquote(fragment) in headings[dest], error)
                yield path, dest


def links(entries):
    return sum(1 for _ in references(entries))


def check_index(entries):
    """Every current repository guide is reachable from the public index."""
    graph = {}
    for source, target in references(entries):
        graph.setdefault(source, set()).add(target)
    pending = ["docs/README.md"]
    seen = set()
    while pending:
        path = pending.pop()
        if path in seen:
            continue
        seen.add(path)
        pending.extend(graph.get(path, ()))
    missing = sorted(path for path in entries if path.startswith("docs/") and path.endswith(".md")
                     and path not in seen)
    need(not missing, "Unindexed documents: " + ", ".join(missing))


def check_layout(items):
    """Repository source conventions; historical package validation remains unchanged."""
    from export_public import AGENT_ENTRIES
    fixed = {"AGENTS.md", "README.md", "SECURITY.md", "CONTRIBUTING.md", "SKILL.md", "PROFILE.md", "CHANGELOG.md", "VERSION"}
    for name in items:
        if name in ("LICENSE", ".github/workflows/acceptance.yml", "deploy/compose.yaml") or name in AGENT_ENTRIES:
            continue
        parts = name.split("/")
        for folder in parts[:-1]:
            need(re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", folder), "Invalid directory name: " + name)
        filename = parts[-1]
        if name in ("site/Dockerfile", "site/Dockerfile.dockerignore",
                    "server/Dockerfile", "server/Dockerfile.dockerignore",
                    "server/registryd/__init__.py", "site/pnpm-lock.yaml"):
            continue
        if parts[0] == "site" and re.fullmatch(r"[a-z][a-z0-9-]*\.(html|css|ts|mjs)", filename):
            continue
        if filename in fixed or filename.startswith("."):
            continue
        pattern = r"[a-z][a-z0-9]*(?:_[a-z0-9]+)*\.py" if filename.endswith(".py") else r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*\.(?:md|json)"
        need(re.fullmatch(pattern, filename), "Invalid source filename: " + name)
    profile_roots = [name.rsplit("/", 1)[0] for name in items
                     if name.startswith("profiles/") and name.endswith("/profile.json")]
    for folder in profile_roots:
        missing = [name for name in SOURCE_FILES if folder + "/" + name not in items]
        need(not missing, "Profile source requires eight base files: " + folder + " " + str(missing))
    ids = [Path(folder).name for folder in profile_roots]
    for name, content in items.items():
        if name.startswith("docs/prompts/") and name.endswith(".md"):
            text = content.decode("utf8")
            need(not any(key in text for key in ids), "Project content belongs in docs/examples: " + name)
    config_name = "config/distribution.json"
    if config_name in items:
        config = decode(items[config_name])
        example = config.get("examplePrompt", "")
        need(example.startswith("docs/examples/") and ".." not in Path(example).parts
             and example in items, "Configured examplePrompt must exist under docs/examples")


def source(sync=False):
    from sync_contract import sync as sync_contract
    sync_contract()
    root = pkg.root
    paths = [*root.glob("*.md"), root / "LICENSE"]
    for name in ("packages", "profiles", "skills", "docs", "scripts", "tests", "config", "releases", "server", "site", "deploy"):
        if name == "site" and (root / name).exists():
            paths.extend(path for path in (root / name).iterdir() if path.is_file())
            for folder in ("src", "tests"):
                paths.extend((root / name / folder).rglob("*"))
        else:
            paths.extend((root/name).rglob("*"))
    items = {p.relative_to(root).as_posix(): p.read_bytes() if p.suffix in (".md", ".json") else b""
             for p in paths if p.is_file() and not p.is_symlink()}
    check_layout(items)
    from release_tool import load_record
    records = {path.stem: load_record(path) for path in (root / "releases").glob("*.json")}
    for key, record in records.items():
        need(key == record["id"], "Release ID differs from filename")
        seen = {key}
        while record["previousRelease"] is not None:
            previous = record["previousRelease"]
            need(previous in records and previous not in seen, "Broken or cyclic release history")
            seen.add(previous)
            older = records[previous]
            need(all(record["packages"].get(name) == digest for name, digest in older["packages"].items()),
                 "Release removed or changed historical package")
            record = older
    from export_public import collect
    collect()
    print("Source links:", links(items))
    need("## " + pkg.version + " " in (pkg.skill/"CHANGELOG.md").read_text(encoding="utf8"), "Core changelog")
    for path in (root/"profiles").glob("*/profile.json"):
        meta = decode(path.read_bytes())
        need(meta["id"] == path.parent.name, "Profile id differs from directory")
        feature_summary((path.parent / "PROFILE.md").read_bytes())
        for name in ("PROFILE.md", "CHANGELOG.md"):
            entry = path.parent/name
            if entry.exists():
                text = entry.read_text(encoding="utf8")
                versions = re.findall(r'(?<![\d.])\d+\.\d+\.\d+(?![\d.])', text)
                if versions:
                    need(versions[0] == meta["version"], f"Version drift: {entry}")


def archive(path):
    with ZipFile(path) as z:
        entries = {n:z.read(n) for n in z.namelist()}
    for name, file in pkg.common.items():
        need(entries.get(pkg.name + "/" + name) == file.read_bytes(), "Source/package drift: " + name)
    print("ZIP links:", links(entries))


def replace_one(text, pattern, value):
    result, n = re.subn(pattern, lambda _:value, text, flags=re.M)
    need(n == 1, "Expected one release field: " + pattern)
    return result


def online_fields(text, config, records):
    base = config["registry"].rsplit("/", 1)[0]
    verified = [record for record in records if record["deployment"]["status"] == "verified"
                and record["deployment"]["baseUrl"].rstrip("/") == base]
    need(verified, "Missing verified release for installation example")
    record = max(verified, key=lambda item: item["deployment"]["verifiedAt"])
    key = config["exampleProfile"]
    v, pv = record["coreVersion"], record["profiles"][key]
    core = f"core/{v}/{pkg.name}-{v}.zip"
    profile = f"profiles/{key}/{pv}/{key}-{pv}.zip"
    published, marker, candidate = text.partition("### 本地候选验收")
    need(marker, "Missing candidate example")
    command = (f'resolve-set --project "$PROJECT_ROOT" --peer {key}@{pv}'
               if pkg.manage.version(v) >= (1, 6, 0)
               else f'resolve --project "$PROJECT_ROOT" --profile {key} --version {pv}')
    fields = [
        (r"^请安装 api-contract-kit [0-9.]+，并通过 Skill 独立接入 [a-z0-9-]+ [0-9.]+。",
         f"请安装 api-contract-kit {v}，并通过 Skill 独立接入 {key} {pv}。"),
        (r"^https://\S+/$", base + "/"),
        (r"^核心相对路径 .*\nSHA-256 .*", f"核心相对路径 {core}\nSHA-256 {record['packages'][core]}"),
        (r"^配置相对路径 .*\nSHA-256 .*", f"配置相对路径 {profile}\nSHA-256 {record['packages'][profile]}"),
        (r"configure --registry \S+", "configure --registry " + config["registry"]),
        (r'^python3 scripts/manage.py import "\$PROFILE_ZIP" --sha256 \S+ --keep-active',
         f'python3 scripts/manage.py import "$PROFILE_ZIP" --sha256 {record["packages"][profile]} --keep-active'),
        (r'^python3 scripts/manage.py resolve(?:-set)? --project "\$PROJECT_ROOT" .*',
         "python3 scripts/manage.py " + command)]
    for pattern, value in fields:
        published = replace_one(published, pattern, value)
    return published + marker + candidate


def instructions(site, sync):
    reg = decode((site/"registry.json").read_bytes())
    values, sums = verify(site)
    need(reg["name"] == pkg.name and sums == (site/"SHA256SUMS").read_bytes(), "Invalid snapshot")
    for group in [reg["core"],*reg["profiles"].values(),*reg.get("archivedProfiles",{}).values()]:
        for item in group["versions"].values():
            need(values.get(item["url"]) == item["sha256"], "Incorrect registry hash")
    v = pkg.version
    need(reg["core"]["latest"] == v, "Latest core version drift")
    core = reg["core"]["versions"][v]
    archive(site / core["url"])
    if sync:
        config = decode((pkg.root / "config/distribution.json").read_bytes())
        key = config["exampleProfile"]
        pv = reg["profiles"][key]["latest"]
        profile = reg["profiles"][key]["versions"][pv]
        path = pkg.root / config["examplePrompt"]
        original = path.read_text(encoding="utf8")
        from release_tool import load_record
        records = (load_record(p) for p in (pkg.root / "releases").glob("*.json"))
        text = online_fields(original, config, records)
        published, marker, candidate = text.partition("### 本地候选验收")
        fields = [
            (r"^候选核心 .*\nSHA-256 .*", f"候选核心 {core['url']}\nSHA-256 {core['sha256']}"),
            (r"^候选配置 .*\nSHA-256 .*", f"候选配置 {profile['url']}\nSHA-256 {profile['sha256']}"),
            (r'^python3 scripts/manage.py import "\$PROFILE_ZIP" --sha256 \S+ --keep-active',
             f'python3 scripts/manage.py import "$PROFILE_ZIP" --sha256 {profile["sha256"]} --keep-active'),
            (r'^python3 scripts/manage.py resolve-set --project "\$PROJECT_ROOT" --peer \S+',
             f'python3 scripts/manage.py resolve-set --project "$PROJECT_ROOT" --peer {key}@{pv}')]
        for pattern, value in fields:
            candidate = replace_one(candidate, pattern, value)
        text = published + marker + candidate
        if text != original:
            path.write_text(text, encoding="utf8")
    print("Snapshot and core verification OK")


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--site",type=Path)
    parser.add_argument("--sync",action="store_true",help="Refresh release fields in the handoff prompt")
    parser.add_argument("--archive",type=Path)
    args=parser.parse_args()
    if args.sync and not args.site:
        parser.error("--sync requires --site")
    source(args.sync)
    if args.archive:
        archive(args.archive)
    if args.site:
        instructions(args.site,args.sync)
