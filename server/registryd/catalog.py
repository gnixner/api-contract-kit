"""Public text only. Full documents are read from the selected generation."""
import io
import json
import re
from zipfile import ZipFile

from .errors import Gone, NotFound, ValidationFailed
from .util import dumps, digest


def package_bytes(volume, entry):
    data = (volume.packages / entry["url"]).read_bytes()
    if digest(data) != entry["sha256"]:
        raise ValidationFailed("文档来源摘要不符")
    return data


def package_files(volume, snapshot, pid, version, filename=None, *, include_listing=False):
    """Read only the exact published version from this generation's public inventory."""
    registry = json.loads((snapshot / "registry.json").read_bytes())
    manifest = json.loads((snapshot / "manifest.json").read_bytes())
    core = pid == "core"
    group = registry["core"] if core else registry["profiles"].get(pid)
    if not group:
        if any(path.startswith(f"profiles/{pid}/") for path in manifest.get("deleted", [])):
            raise Gone("配置已删除")
        raise NotFound("配置不存在")
    version = version or group["latest"]
    entry = group["versions"].get(version)
    if not entry or manifest["packages"].get(entry["url"]) != entry["sha256"]:
        if any(path.startswith(f"profiles/{pid}/{version}/") for path in manifest.get("deleted", [])):
            raise Gone("该版本已撤回")
        raise NotFound("版本不存在")
    prefix = "api-contract-kit/" if core else ""
    with ZipFile(io.BytesIO(package_bytes(volume, entry))) as archive:
        files = {}
        for info in archive.infolist():
            if info.is_dir() or not info.filename.startswith(prefix):
                continue
            name = info.filename[len(prefix):]
            if not re.fullmatch(r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*", name) or any(
                    part in (".", "..") for part in name.split("/")):
                raise ValidationFailed("包内文件路径无效")
            if name in files:
                raise ValidationFailed("包内文件名重复")
            files[name] = info
        if filename is None:
            return {"version": version, "files": sorted(files)}
        if filename not in files:
            raise NotFound("文件不存在")
        if files[filename].file_size > 2 * 1024 * 1024:
            raise ValidationFailed("文件超过预览限制")
        try:
            text = archive.read(files[filename]).decode("utf8")
            if include_listing:
                return text, {"version": version, "files": sorted(files)}
            return text
        except UnicodeDecodeError as exc:
            raise ValidationFailed("文件不是 UTF-8 文本") from exc


def documents(volume, entry, core=False):
    data = package_bytes(volume, entry)
    with ZipFile(io.BytesIO(data)) as archive:
        prefix = "api-contract-kit/" if core else ""
        names = ["SKILL.md"] if core else sorted(n for n in archive.namelist() if n.endswith(".md"))
        return {name: archive.read(prefix + name).decode("utf8") for name in names}


def document(volume, registry, path):
    parts = path.split("/", 2)
    if len(parts) != 3:
        raise NotFound("文档不存在")
    _, pid, name = parts
    group = registry["core"] if pid == "core" else registry["profiles"].get(pid)
    if not group:
        raise NotFound("文档不存在")
    entry = group["versions"][group["latest"]]
    if pid == "core" and re.fullmatch(r"(?:references|docs|assets)/[a-z0-9-]+\.md", name):
        data = package_bytes(volume, entry)
        with ZipFile(io.BytesIO(data)) as archive:
            try:
                return archive.read("api-contract-kit/" + name)
            except KeyError:
                raise NotFound("文档不存在")
    docs = documents(volume, entry, pid == "core")
    if name not in docs:
        raise NotFound("文档不存在")
    return docs[name].encode()


def build(volume, store, registry, generation, intent, action):
    core = registry["core"]
    core_docs = documents(volume, core["versions"][core["latest"]], True)
    catalog = {"schemaVersion": 1, "generation": generation, "siteId": registry["siteId"],
               "core": {"version": core["latest"], "docs": core_docs}, "profiles": [],
               "deleted": [n["id"] for n in store.list_namespaces() if n["status"] == "deleted"],
               "replacements": registry.get("replacements", {})}
    withdrawn = set(store.get_site_state("withdrawn") or {})
    if action == "withdraw_version":
        withdrawn.add(intent["url"])
    catalog["withdrawn"] = sorted(withdrawn)
    if action in ("delete", "takedown_hard"):
        catalog["deleted"].append(intent["id"])
    for pid, group in registry["profiles"].items():
        row = store.get_namespace(pid)
        owner = row["owner_account_id"] if row else intent.get("owners", {}).get(pid, intent.get("owner"))
        tags = json.loads(row["tags"]) if row else []
        maintainers = json.loads(row["maintainers"]) if row else []
        description = row["description"] if row else ""
        if action == "update_metadata" and intent["id"] == pid:
            tags, description = intent["tags"], intent["description"]
            maintainers = intent["maintainers"]
        entry = group["versions"][group["latest"]]
        docs = documents(volume, entry)
        texts = {}
        truncated = []
        remaining = 256 * 1024
        for name, text in docs.items():
            raw = text.encode()
            excerpt = raw[:min(65536, remaining)].decode("utf8", errors="ignore")
            texts[name] = excerpt
            remaining -= len(excerpt.encode())
            if text != excerpt:
                truncated.append(name)
        catalog["profiles"].append({
            "id": pid, "name": entry["name"], "author": store.get_account(owner)["label"],
            "description": description, "tags": tags, "maintainers": maintainers,
            "status": group.get("status", "active"),
            "latest": group["latest"], "versions": group["versions"], "docs": texts,
            "truncated": truncated})
    result = dumps(catalog)
    if len(result) > 16 * 1024 * 1024:
        raise ValidationFailed("目录超过 16 MiB")
    return result
