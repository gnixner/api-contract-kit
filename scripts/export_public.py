"""Create a source-only candidate without copying Git history or deployment data."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
from urllib.parse import urlsplit

from sync_contract import ROOT, sync


AGENT_ENTRIES = ("CLAUDE.md", "GEMINI.md")
FILES = (
    "LICENSE",
    ".gitignore", ".github/workflows/acceptance.yml", "README.md", "AGENTS.md", "SECURITY.md", "CONTRIBUTING.md",
    "docs/README.md", "docs/prompts/installation.md",
    "docs/skill/profile-composition.md", "docs/profile/contribution.md",
    "docs/maintenance/README.md", "docs/maintenance/acceptance.md",
    "docs/maintenance/repository-conventions.md", "docs/maintenance/documentation.md",
    "docs/site/acceptance.md", "docs/delivery/deployment.md", "docs/delivery/release-lifecycle.md",
    "docs/server/api.md", "docs/server/acceptance.md", "docs/server/operations.md",
    "packages/contract/ack_contract.py", "packages/contract/ack_credentials.py", "server/admin.py", "server/README.md",
    "server/CHANGELOG.md", "server/Dockerfile", "server/Dockerfile.dockerignore",
    "site/README.md", "site/CHANGELOG.md", "site/Dockerfile", "site/Dockerfile.dockerignore",
    "site/index.html", "site/tsconfig.json", "site/package.json", "site/pnpm-lock.yaml",
    "site/renderer.py", "site/serve.py", "site/tests/acceptance.mjs", "site/build-icons.mjs",
    "scripts/acceptance.py", "scripts/build_site.py", "scripts/check_docs.py", "scripts/export_public.py",
    "scripts/package_skill.py", "scripts/release_tool.py", "scripts/serve.py", "scripts/sync_contract.py",
    "deploy/compose.yaml", "scripts/render_proxy.py", "scripts/verify_origin.py",
    "tests/test_credentials.py", "tests/fixtures.py", "tests/test_distribution.py", "tests/test_docs.py",
    "tests/test_package_skill.py", "tests/test_release_tool.py",
    "server/registryd/__init__.py", "server/registryd/ack_contract.py", "server/registryd/ack_credentials.py",
    "server/registryd/backup.py",
    "server/registryd/catalog.py", "server/registryd/db.py", "server/registryd/engine.py",
    "server/registryd/remote.py", "server/registryd/inspection.py", "server/registryd/errors.py", "server/registryd/http.py", "server/registryd/migration.py",
    "server/registryd/statecheck.py", "server/registryd/util.py", "server/registryd/volume.py",
    "server/tests/test_deployment.py", "server/tests/helpers.py", "server/tests/test_author_guide.py", "server/tests/test_cli.py",
    "server/tests/test_disclosure.py", "server/tests/test_engine.py", "server/tests/test_http.py",
    "site/tests/test_site.py", "site/src/app.ts", "site/src/highlight.ts", "site/src/icons.ts",
    "site/src/markdown.ts", "site/src/style.css", "site/src/version-picker.ts",
)
RESTRICTED_DOCS = {
    "docs/validation.md", "docs/skill-assessment.md", "docs/server/registry-service-plan.md",
    "docs/server/implementation-prompt.md", "docs/archive/README.md", "docs/archive/profile-composition-plan.md",
}
PATTERNS = ("scripts/*.py", "tests/*.py", "server/registryd/*.py", "server/tests/*.py",
            "site/tests/*.py", "site/src/*.ts", "site/src/*.css", "site/*.mjs")
SECRET = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----|ack_[a-zA-Z0-9_-]{64}"
                    r"|(?:ghp_|github_pat_|sk-)[a-zA-Z0-9_-]{24,}|https?://[^/\s]+@")


def exclusions():
    """The private workspace may supply more forbidden names, never more export paths."""
    path = ROOT / "config/core-exclusions.json"
    terms = json.loads(path.read_text()) if path.is_file() else []
    distribution = ROOT / "config/distribution.json"
    if distribution.is_file():
        config = json.loads(distribution.read_text())
        for key in ("registry", "httpRegistry"):
            url = urlsplit(config.get(key, ""))
            prefix = url.path.removesuffix("registry.json")
            if prefix not in ("", "/"):
                terms.append(prefix)
            if url.hostname:
                terms.append(url.hostname)
    terms.extend(p.parent.name for p in (ROOT / "profiles").glob("*/profile.json"))
    return {term.casefold() for term in terms if term and term not in ("/Users/", "/home/")}


def check_doc_inventory(root, names):
    restricted = RESTRICTED_DOCS.intersection(names)
    if restricted or any(name.startswith(("docs/archive/", "docs/examples/", "profiles/", "config/", "releases/"))
                         for name in names):
        raise ValueError("受限文档或项目资料不得纳入公开清单")
    for folder in ("docs", "skills", "server", "site", "scripts", "tests", "packages"):
        for directory, subdirs, files in os.walk(root / folder):
            base = Path(directory).relative_to(root)
            subdirs[:] = [d for d in subdirs if (base / d).as_posix() not in
                          ("site/node_modules", "site/dist", "docs/examples")]
            for filename in files:
                name = (base / filename).as_posix()
                if name.endswith(".md") and name not in names and name not in RESTRICTED_DOCS:
                    raise ValueError("未归类的文档 " + name)
    for path in root.glob("*.md"):
        if path.name not in names:
            raise ValueError("未归类的文档 " + path.name)


def collect():
    import package_skill as pkg
    sync()
    names = set(FILES).union(AGENT_ENTRIES)
    names.update(path.relative_to(ROOT).as_posix() for path in pkg.common.values())
    for pattern in PATTERNS:
        for path in ROOT.glob(pattern):
            name = path.relative_to(ROOT).as_posix()
            if name not in names:
                raise ValueError("新增源码须先确认公开范围 " + name)
    check_doc_inventory(ROOT, names)
    forbidden = exclusions()
    output = {}
    for name in sorted(names):
        path = ROOT / name
        if path.resolve() != path or not path.is_file():
            raise ValueError("拒绝链接或缺失文件 " + name)
        data = path.read_bytes()
        text = data.decode("utf8")
        if name in AGENT_ENTRIES and text != "@AGENTS.md\n":
            raise ValueError("Agent 入口须直接引用 AGENTS.md " + name)
        combined = (name + "\n" + text).casefold()
        if (SECRET.search(text) or any(term in combined for term in forbidden)
                or re.search(r"(?:/Users/|/home/)[a-zA-Z0-9_-]+", text)
                or re.search(r"https?://(?:10\.|192\.168\.|172\.(?:1[6-9]|2\d|3[01])\.)", text)):
            raise ValueError("公开边界检查失败 " + name)
        output[name] = data
    import check_docs
    check_docs.check_index(output)
    return output


def verify_inventory(items, files):
    if files != items.keys():
        raise ValueError("公开源码清单不符，检查新增或遗漏文件")


def verify_tracked():
    items = collect()
    tracked = subprocess.check_output(["git", "ls-files", "-z", "--cached"], cwd=ROOT)
    files = {name.decode("utf8") for name in tracked.split(b"\0") if name}
    verify_inventory(items, files)
    changes = subprocess.check_output(
        ["git", "status", "--porcelain=v1", "-z", "--untracked-files=all"], cwd=ROOT)
    if changes:
        raise ValueError("请在干净的公开源码检出目录核对受控文件")
    print("公开仓库受控文件检查通过", len(files))


def export():
    import check_docs
    import package_skill as pkg
    items = collect()
    check_docs.check_layout(items)
    manifest = "".join(f"{hashlib.sha256(data).hexdigest()}  {name}\n" for name, data in items.items())
    label = f"public-candidate-{pkg.version}-{hashlib.sha256(manifest.encode()).hexdigest()[:12]}"
    pkg.out.mkdir(exist_ok=True)
    target = pkg.out / label
    if pkg.out.is_symlink() or target.exists() or target.is_symlink():
        raise ValueError("拒绝覆盖候选目录 " + label)
    with tempfile.TemporaryDirectory(dir=pkg.out) as work:
        stage = Path(work) / "source"
        for name, data in items.items():
            dest = stage / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
        with (pkg.out / (label + ".sha256")).open("x", encoding="utf8") as file:
            file.write(manifest)
        stage.rename(target)
    print(target)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--tracked", action="store_true")
    args = parser.parse_args()
    if args.tracked:
        verify_tracked()
    elif args.check:
        print("公开候选文件数", len(collect()))
    else:
        export()
