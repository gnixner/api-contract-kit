"""Optional offline-first Profile manager. Python 3.9+ standard library."""
import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time
from urllib.parse import urlsplit
from urllib.request import build_opener, HTTPRedirectHandler, Request
from zipfile import BadZipFile

from ack_contract import (
    MAX_SIZE, MAX_FILES, NAME, need, version, ident, compatible, digest, unique,
    decode, validate_profile, unpack, core_inventory, core_identity, unpack_core,
)


ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / ".manager"
PROFILES = ROOT / "profiles"


def local(path, default=None):
    need(not path.is_symlink(), "拒绝链接文件")
    if default is not None and not path.exists():
        return default
    return decode(path.read_bytes())


def save(file, data):
    with tempfile.NamedTemporaryFile(dir=DATA, delete=False) as tmp:
        tmp.write(json.dumps(data, ensure_ascii=False, indent=2).encode())
    try:
        os.replace(tmp.name, file)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


@contextmanager
def lock():
    DATA.mkdir(exist_ok=True)
    flag = DATA / "busy"
    try:
        flag.mkdir()
    except FileExistsError:
        raise ValueError("另一管理操作正在执行。若曾异常退出，先确认无活动进程并检查 .manager/busy")
    try:
        yield
    finally:
        flag.rmdir()


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise ValueError("禁止重定向")


def registry_url(url, insecure=False):
    p = urlsplit(url)
    need(p.scheme == "https" or (p.scheme == "http" and insecure), "HTTP 必须明确允许")
    need(p.hostname and p.username is None and not p.query and not p.fragment and not any(c.isspace() for c in url) and
         "\\" not in url and p.path.endswith("/registry.json"), "需要可信的 registry.json 完整地址")
    return url


def fetch(url):
    with build_opener(NoRedirect).open(Request(url, headers={"Cache-Control": "no-cache"}), timeout=6) as r:
        need(r.status == 200, "下载响应异常")
        data = r.read(MAX_SIZE + 1)
        need(len(data) <= MAX_SIZE, "下载超限")
        return data


def registry(url, expected_sha256=None):
    raw = fetch(url)
    if expected_sha256 is not None:
        need(digest(raw) == expected_sha256.lower(), "注册表与独立可信摘要不符")
    doc = decode(raw)
    need(doc["schemaVersion"] == 1 and doc["name"] == NAME, "Registry 版本或名称不匹配")
    need(isinstance(doc["profiles"], dict), "无效配置清单")
    for name, group in [("core", doc["core"]), *doc["profiles"].items()]:
        ident(name)
        entries = group["versions"]
        need(group["latest"] == max(entries, key=version), "Registry 最新版本与明细不一致")
        for v, item in entries.items():
            prefix = "core" if group is doc["core"] else "profiles/" + name
            need(re.fullmatch(re.escape(prefix + "/" + v + "/") + r"[a-z0-9.-]+\.zip", item["url"])
                 and re.fullmatch(r"[0-9a-f]{64}", item["sha256"]), "包路径或摘要不合法")
            if group is not doc["core"]:
                compatible(item["compatibleCore"], "1.0.0")
    return doc


def member(value):
    need(isinstance(value, dict) and "id" in value and set(value) <= {"id", "version"},
         "Profile 成员只允许 id 和可选 version")
    name = ident(value["id"])
    need(name not in ("generic", "core"), "保留的 Profile ID")
    if "version" in value:
        version(value["version"])
    return value


def members(primary, peers):
    need(isinstance(peers, list), "peers 必须是数组")
    items = ([primary] if primary is not None else []) + peers
    names = [member(item)["id"] for item in items]
    need(len(names) == len(set(names)), "主配置或协作配置重复")
    return items


def project_binding(project, *, read_rules=True):
    """Read declarations only. A missing installation must not block planning."""
    need(project.is_dir(), "目标项目根目录不存在")
    path = project / ".api-contract-kit.json"
    legacy = project / ".api-contract-docs.json"
    need(not (legacy.exists() and path.exists()), "存在两份项目绑定，请先合并")
    if legacy.exists():
        path = legacy
    config = local(path, {})
    primary, peers = None, []
    schema = config.get("schemaVersion", 1)
    if path.exists():
        need(type(schema) is int and "schemaVersion" in config, "不支持的项目绑定")
        if schema == 2:
            need(path != legacy and set(config) <= {"schemaVersion", "primary", "peers", "supplement"},
                 "不支持的项目绑定")
            primary = member(config["primary"]) if "primary" in config else None
            peers = config.get("peers", [])
        else:
            need(schema == 1 and set(config) <= {"schemaVersion", "profile", "profileVersion", "supplement"},
                 "不支持的项目绑定")
            primary = {"id": ident(config.get("profile"))}
            if "profileVersion" in config:
                primary["version"] = config["profileVersion"]
    elif read_rules:
        rules = set()
        for filename in ("AGENTS.md", "CLAUDE.md"):
            f = project / filename
            if f.is_file() and not f.is_symlink():
                rules.update(re.findall(r"^api-contract-(?:docs|kit)-profile:[ \t]*([^\n]*)",
                                        f.read_text(encoding="utf-8"), re.M))
        need(len(rules) <= 1, "项目声明有冲突")
        if rules:
            primary = {"id": ident(next(iter(rules)))}
    members(primary, peers)
    extra = config.get("supplement")
    if "supplement" in config:
        need(isinstance(extra, str), "补充文档路径无效")
        f = Path(extra)
        need(not f.is_absolute() and ".." not in f.parts and f.suffix == ".md" and
             project in (project / f).resolve().parents, "补充文档缺失或越界")
    return {"schemaVersion": schema, "primary": primary, "peers": peers, "supplement": extra}


def supplement(project, binding):
    extra = binding["supplement"]
    if extra is not None:
        need((project / extra).is_file(), "补充文档缺失或越界")
    return extra


def binding(project, requested, pinned):
    config = project_binding(project, read_rules=not requested)
    need(config["schemaVersion"] == 1, "新版绑定请使用 resolve-set")
    primary = config["primary"] or {}
    selected = primary.get("id")
    if requested == "generic":
        return None, None, None
    extra = None
    if requested and requested != selected:
        selected = ident(requested)
    else:
        lock_version = primary.get("version")
        if lock_version:
            need(pinned is None or pinned == lock_version, "与项目锁定版本冲突")
            pinned = lock_version
        extra = supplement(project, config)
    if pinned is not None:
        version(pinned)
        need(selected, "版本缺少配置名")
    return selected, pinned, extra


def selection(value):
    name, marker, requested = value.partition("@")
    item = {"id": name}
    if marker:
        item["version"] = requested
    return member(item)


def resolve_set(args, core):
    verify_core()
    project = args.project.resolve()
    explicit = bool(args.primary or args.peer)
    config = project_binding(project, read_rules=not (explicit or args.generic))
    need(not ((args.plan or args.generic) and explicit), "--plan 和 --generic 不能与成员选择同时使用")
    if args.plan:
        return {"core": core, **config}
    need(len(args.primary) <= 1, "只能选择一个主 Profile")
    primary = config["primary"]
    peers = []
    if args.generic:
        primary = None
    elif explicit:
        primary = selection(args.primary[0]) if args.primary else None
        peers = [selection(value) for value in args.peer]
    chosen = members(primary, peers)
    locks = {item["id"]: item["version"] for item in members(config["primary"], config["peers"])
             if "version" in item}
    result = {"core": core, "primary": None, "peers": [], "supplement": None, "issues": []}
    same_primary = primary and config["primary"] and primary["id"] == config["primary"]["id"]
    if not args.generic and (config["schemaVersion"] == 2 or same_primary):
        try:
            result["supplement"] = supplement(project, config)
        except (OSError, ValueError) as exc:
            result["issues"].append({"field": "supplement", "path": config["supplement"],
                                     "error": str(exc)})
    groups = state()["profiles"] if chosen else {}
    for item in chosen:
        name = item["id"]
        group = groups.get(name)
        pinned = locks.get(name) or item.get("version")
        selected = {"id": name, "version": pinned, "pinned": bool(pinned)}
        try:
            need(name not in locks or item.get("version", pinned) == pinned, "与项目锁定版本冲突")
            need(group is not None, "指定的配置未安装")
            v = pinned or group["active"]
            selected["version"] = v
            need(v in group["versions"], "需要安装精确版本")
            record = group["versions"][v]
            entry = inspect_profile(name, v, core, record)
            selected.update(entry=entry.relative_to(ROOT).as_posix(), hash=record["hash"], source=record["source"])
        except (ValueError, OSError, KeyError, TypeError) as exc:
            result["issues"].append({"id": name, "version": selected["version"], "error": str(exc)})
        if item is primary:
            result["primary"] = selected
        else:
            result["peers"].append(selected)
    return result


def tree_hash(files):
    return digest(json.dumps({f: digest(b) for f, b in files.items()}, sort_keys=True).encode())


def inspect_profile(name, v, core, record):
    path = PROFILES / ident(name)
    version(v)
    need(not path.is_symlink() and not (path / v).is_symlink(), "拒绝配置目录链接")
    path = path / v
    files = {}
    for f in path.iterdir():
        need(f.is_file() and not f.is_symlink() and f.stat().st_size <= MAX_SIZE and len(files) < MAX_FILES,
             "非法 Profile 文件")
        files[f.name] = f.read_bytes()
    validate_profile(files, name, v, core)
    need(tree_hash(files) == record["hash"], f"{name}@{v} 已被修改，请备份后人工处理")
    return path / "PROFILE.md"


def require_installation():
    need((ROOT / "manifest.json").is_file(),
         "当前目录缺少安装清单。请在已校验并解压的核心 ZIP 目录运行。源码维护请用 profile_tool.py 或仓库 scripts/package_skill.py。")


def state():
    baseline = local(ROOT / "manifest.json")
    data = local(DATA / "state.json", {"schemaVersion": 1, "profiles": {}})
    need(data["schemaVersion"] == 1, "安装记录不兼容")
    for name, group in baseline["profiles"].items():
        current = data["profiles"].setdefault(name, group)
        for v, record in group["versions"].items():
            current["versions"].setdefault(v, record)
    return data


def verify_core():
    inventory = core_inventory(local(ROOT / "manifest.json"))
    for rel, expected in inventory.items():
        p = ROOT / rel
        need(not p.is_symlink() and ROOT in p.resolve().parents and digest(p.read_bytes()) == expected,
             "核心文件缺失或被修改 " + rel)
    core_identity((ROOT / "VERSION").read_bytes(), (ROOT / "SKILL.md").read_bytes())


def verify_installed(data, core):
    verify_core()
    seen = set()
    for name, group in data["profiles"].items():
        need(group["active"] in group["versions"], "活动版本缺失")
        for v, rec in group["versions"].items():
            seen.add(inspect_profile(name, v, core, rec).parent)
    if PROFILES.exists():
        for folder in PROFILES.iterdir():
            need(folder.is_dir() and not folder.is_symlink(), "存在未登记文件")
            for item in folder.iterdir():
                need(item in seen, "存在本地未登记目录或文件，保留并人工核对 " + item.name)


def activate(group, value):
    old = group.get("active")
    if old and old != value:
        group.setdefault("history", []).append(old)
    group["active"] = value


def verify_source(group, source):
    need(all(record["source"] == source for record in group["versions"].values()),
         "同一 ID 的来源不同，请使用独立安装目录")


def migrate_source(args, data, cfg, core):
    """Verify every affected version before atomically switching installation state."""
    old = registry_url(args.source, insecure=True)
    new = registry_url(args.registry, insecure=args.allow_http)
    need(old != new and cfg.get("registry") == old, "当前注册表与原来源不符")
    need(re.fullmatch(r"[a-fA-F0-9]{64}", args.registry_sha256), "需要独立可信的清单摘要")
    verify_installed(data, core)
    remote = registry(new, args.registry_sha256)
    affected = []
    for name, group in data["profiles"].items():
        records = group["versions"]
        if all(record["source"] == "local" for record in records.values()):
            continue
        verify_source(group, old)
        versions = remote["profiles"].get(name, {}).get("versions", {})
        for v, record in records.items():
            need(v in versions, f"{name}@{v} 不在新清单，停止迁移")
            entry = versions[v]
            blob = fetch(new.rsplit("/", 1)[0] + "/" + entry["url"])
            need(digest(blob) == entry["sha256"], "下载摘要不匹配")
            files = unpack(blob)
            meta = validate_profile(files, name, v, core)
            need(meta["compatibleCore"] == entry["compatibleCore"] and tree_hash(files) == record["hash"],
                 f"{name}@{v} 内容与本地安装不符")
            affected.append(f"{name}@{v}")
    if args.apply:
        for group in data["profiles"].values():
            for record in group["versions"].values():
                if record["source"] == old:
                    record["source"] = new
        # Save the effective config and version records in one atomic state switch.
        data["config"] = {"registry": new, "allowHttp": new.startswith("http:"), "autoCheck": False}
        save(DATA / "state.json", data)
    return {"source": old, "registry": new, "versions": sorted(affected), "applied": args.apply}


def install(data, core, files, name, v, source, active):
    validate_profile(files, name, v, core)
    existing = data["profiles"].get(name)
    if existing:
        verify_source(existing, source)
    parent = PROFILES / name
    need(not parent.is_symlink(), "拒绝配置目录链接")
    parent.mkdir(parents=True, exist_ok=True)
    dest = parent / v
    group = data["profiles"].setdefault(name, {"versions": {}})
    records = group["versions"]
    record = {"source": source, "hash": tree_hash(files)}
    if records:
        inspect_profile(name, group["active"], core, records[group["active"]])
    if v in records:
        inspect_profile(name, v, core, records[v])
        need(records[v]["hash"] == record["hash"], "拒绝同版本覆盖")
    else:
        need(not (dest.exists() or dest.is_symlink()), "保留已有本地目录，拒绝覆盖")
    if active or "active" not in group:
        activate(group, v)
    if v not in records:
        records[v] = record
        # Stage on the same volume. A failed state switch must not change the active version.
        with tempfile.TemporaryDirectory(dir=DATA) as d:
            stage = Path(d) / "contents"
            stage.mkdir()
            for f, content in files.items():
                (stage / f).write_bytes(content)
            os.rename(stage, dest)
            try:
                save(DATA / "state.json", data)
            except Exception:
                os.rename(dest, stage)
                raise
    else:
        save(DATA / "state.json", data)
    return {"installed": name, "version": v, "active": group["active"]}


def compatible_versions(group, core):
    return sorted((v for v, entry in group["versions"].items()
                   if compatible(entry["compatibleCore"], core)), key=version)


def check(args, cfg, core, data):
    auto = args.auto
    if auto:
        if not cfg.get("autoCheck") or os.environ.get("CI") or not cfg.get("registry"):
            return {"skipped": "disabled/offline/CI"}
        previous = local(DATA / "last-check.json", {})
        elapsed = time.time() - previous.get("at", 0)
        if previous.get("registry") == cfg["registry"] and 0 <= elapsed < 86400:
            return {"skipped": "checked within 24h"}
        save(DATA / "last-check.json", {"at": int(time.time()), "registry": cfg["registry"]})
    doc = registry(registry_url(cfg.get("registry", ""), cfg.get("allowHttp", False)))
    newest = doc["core"]["latest"]
    info = {"core": core, "latestCore": newest, "coreUpdate": version(newest) > version(core),
            "profiles": {}}
    for name, current in data["profiles"].items():
        active = current["active"]
        remote = doc["profiles"].get(name)
        source = current["versions"][active]["source"]
        entry = info["profiles"][name] = {"active": active, "source": source}
        if any(record["source"] != cfg["registry"] for record in current["versions"].values()):
            entry["status"] = "local" if source == "local" else "different source"
            continue
        if not remote:
            move = doc.get("replacements", {}).get(name)
            if move:
                target = ident(move["replacement"])
                need(target in doc["profiles"] and isinstance(move["reason"], str), "配置迁移声明无效")
                entry.update(status="archived", replacement=target, reason=move["reason"])
            else:
                entry["status"] = "not listed"
            continue
        if active not in remote["versions"]:
            entry["status"] = "version unavailable"
        elif remote.get("status") == "deprecated":
            entry["status"] = "deprecated"
        versions = compatible_versions(remote, core)
        best = versions[-1] if versions else None
        entry.update(latest=remote["latest"], compatible=best,
                     update=bool(best and version(best) > version(active)),
                     changes=remote["versions"][best].get("changes", []) if best else [])
    project = args.project.resolve()
    config = project_binding(project)
    supplement(project, config)
    primary = config["primary"] or {}
    info.update(projectProfile=primary.get("id"), projectPin=primary.get("version"))
    if config["schemaVersion"] == 2:
        info["projectPeers"] = config["peers"]
    for item in members(config["primary"], config["peers"]):
        name, pin = item["id"], item.get("version")
        warning = None
        if name not in data["profiles"]:
            warning = "项目配置未安装"
        elif pin and pin not in data["profiles"][name]["versions"]:
            warning = "项目锁定版本未安装"
        if warning and item is config["primary"]:
            info["bindingWarning"] = warning
        elif warning:
            info.setdefault("peerWarnings", {})[name] = warning
    return info


def run(args):
    core = (ROOT / "VERSION").read_text().strip()
    version(core)
    for directory in (DATA, PROFILES):
        need(not directory.is_symlink(), "拒绝符号链接目录")
    if args.command == "resolve-set":
        return resolve_set(args, core)
    defaults = local(ROOT / "defaults.json", {})
    data = state()
    cfg = data["config"] if "config" in data else local(DATA / "config.json", defaults.copy())
    groups = data["profiles"]
    cmd = args.command
    if cmd == "resolve":
        verify_core()
        name, pin, extra = binding(args.project.resolve(), args.profile, args.version)
        if not name:
            return {"core": core, "mode": "generic"}
        need(name in groups, "指定的配置未安装 " + name)
        group = groups[name]
        v = pin or group["active"]
        need(v in group["versions"], "需要安装精确版本 " + name + "@" + v)
        file = inspect_profile(name, v, core, group["versions"][v])
        return {"core": core, "profile": name, "version": v, "pinned": bool(pin),
                "entry": file.relative_to(ROOT).as_posix(), "supplement": extra,
                "source": group["versions"][v]["source"]}
    if cmd == "status":
        return {"core": core, "config": cfg, "profiles": groups,
                "lastAutoCheck": local(DATA / "last-check.json", {}).get("at")}
    if cmd == "doctor":
        verify_installed(data, core)
        return {"integrity": "ok", "core": core, "profiles": sorted(groups)}
    if cmd == "migrate-source":
        return migrate_source(args, data, cfg, core)
    if cmd == "configure":
        verify_core()
        need(not (args.auto and args.offline), "离线模式不可启用联网检查")
        url = args.registry or (defaults.get("httpRegistry") if args.http else cfg.get("registry"))
        if args.offline:
            cfg = {"autoCheck": False}
        else:
            need(url, "通用版需显式提供 --registry")
            cfg = {"registry": registry_url(url, args.http or args.allow_http),
                   "allowHttp": url.startswith("http:"), "autoCheck": args.auto}
        if "config" in data:
            data["config"] = cfg
            save(DATA / "state.json", data)
        else:
            save(DATA / "config.json", cfg)
        return cfg
    if cmd == "list":
        verify_core()
        if not args.remote:
            return groups
        return registry(registry_url(cfg.get("registry", ""), cfg.get("allowHttp")))["profiles"]
    if cmd == "check":
        verify_core()
        return check(args, cfg, core, data)
    verify_core()
    if cmd == "import":
        need(args.path.stat().st_size <= MAX_SIZE, "压缩包过大")
        blob = args.path.read_bytes()
        need(digest(blob) == args.sha256.lower(), "离线包校验失败")
        files = unpack(blob)
        meta = decode(files["profile.json"])
        return install(data, core, files, ident(meta["id"]), meta["version"], "local", not args.keep_active)
    name = ident(args.name)
    group = groups.get(name)
    if group:
        inspect_profile(name, group["active"], core, group["versions"][group["active"]])
    if cmd in ("rollback", "use"):
        need(group, "配置未安装")
        if cmd == "rollback":
            need(group.get("history"), "没有可回滚版本")
            v = group["history"].pop()
        else:
            v = args.version
        need(v in group["versions"], "版本未安装")
        inspect_profile(name, v, core, group["versions"][v])
        if cmd == "rollback":
            group["active"] = v
        else:
            activate(group, v)
        save(DATA / "state.json", data)
        return {"profile": name, "active": v}
    if cmd == "update":
        need(group, "请先 install")
        need(group["versions"][group["active"]]["source"] != "local", "本地配置不自动替换，请显式安装")
    url = registry_url(cfg.get("registry", ""), cfg.get("allowHttp"))
    if group:
        verify_source(group, url)
    doc = registry(url)
    if name not in doc["profiles"]:
        move = doc.get("replacements", {}).get(name)
        if move:
            raise ValueError("已归档，请另行安装 " + ident(move["replacement"]) + " 并确认项目绑定")
        raise ValueError("远程未列出配置 " + name)
    remote = doc["profiles"][name]
    options = compatible_versions(remote, core)
    need(options, "没有兼容版本，请先核查核心升级")
    v = args.version or options[-1]
    need(v in options, "指定版本不存在或不兼容")
    if cmd == "update" and group["active"] not in remote["versions"]:
        raise ValueError("当前版本已不在清单中，请核查后明确选择可用版本")
    if cmd == "update" and version(v) <= version(group["active"]):
        return {"unchanged": group["active"], "latest": remote["latest"]}
    item = remote["versions"][v]
    blob = fetch(url.rsplit("/", 1)[0] + "/" + item["url"])
    need(digest(blob) == item["sha256"], "下载摘要不匹配")
    files = unpack(blob)
    meta = validate_profile(files, name, v, core)
    need(meta["compatibleCore"] == item["compatibleCore"], "清单与配置不一致")
    return install(data, core, files, name, v, url, not args.keep_active)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for cmd in ("status", "doctor"):
        commands.add_parser(cmd)
    commands.add_parser("list").add_argument("--remote", action="store_true")
    p = commands.add_parser("resolve-set")
    p.add_argument("--project", type=Path, default=Path.cwd())
    p.add_argument("--primary", action="append", default=[])
    p.add_argument("--peer", action="append", default=[])
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--plan", action="store_true")
    mode.add_argument("--generic", action="store_true")
    for cmd in ("resolve", "check"):
        p = commands.add_parser(cmd)
        p.add_argument("--project", type=Path, default=Path.cwd())
        if cmd == "resolve":
            p.add_argument("--profile")
            p.add_argument("--version")
        else:
            p.add_argument("--auto", action="store_true")
    p = commands.add_parser("configure")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--registry")
    mode.add_argument("--http", action="store_true")
    mode.add_argument("--offline", action="store_true")
    p.add_argument("--allow-http", action="store_true")
    p.add_argument("--auto", action="store_true")
    p = commands.add_parser("migrate-source")
    p.add_argument("--source", required=True, help="当前完整清单地址")
    p.add_argument("--registry", required=True, help="新清单地址")
    p.add_argument("--registry-sha256", required=True, help="独立渠道核验的清单摘要")
    p.add_argument("--allow-http", action="store_true")
    p.add_argument("--apply", action="store_true", help="明确授权后才写入安装记录")
    p = commands.add_parser("import")
    p.add_argument("path", type=Path)
    p.add_argument("--sha256", required=True)
    p.add_argument("--keep-active", action="store_true")
    for cmd in ("install", "update", "rollback", "use"):
        p = commands.add_parser(cmd)
        p.add_argument("name")
        if cmd == "install":
            p.add_argument("--version")
        elif cmd == "use":
            p.add_argument("version")
        else:
            p.set_defaults(version=None)
        if cmd in ("install", "update"):
            p.add_argument("--keep-active", action="store_true")
    args = parser.parse_args()
    try:
        auto = args.command == "check" and args.auto
        require_installation()
        writes = args.command in ("install", "import", "configure", "rollback", "update", "use")
        if args.command == "migrate-source" and args.apply:
            writes = True
        if auto and (os.environ.get("CI") or not state().get("config", local(DATA / "config.json", {})).get("autoCheck")):
            print('{"skipped":"disabled/offline/CI"}')
            return
        if writes or auto:
            need(not DATA.is_symlink(), "非法管理目录")
            with lock():
                result = run(args)
        else:
            result = run(args)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if args.command == "resolve-set" and result.get("issues"):
            return 1
    except (ValueError, OSError, KeyError, TypeError, BadZipFile, RuntimeError, AttributeError) as exc:
        if auto:
            print("更新检查跳过，本地配置不受影响", file=sys.stderr)
            return
        parser.exit(1, f"操作失败: {exc}\n")


if __name__ == "__main__":
    sys.exit(main())
