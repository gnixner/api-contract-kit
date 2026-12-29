"""Pure wire-format validation shared by the registry and the offline client."""
import hashlib
import io
import json
from pathlib import Path, PurePosixPath
import re
import stat
import unicodedata
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED, ZIP_STORED

CONTRACT_VERSION = "1.0.0"
MAX_SIZE = 2 * 1024 * 1024
MAX_FILES = 48
NAME = "api-contract-kit"


def need(ok, msg):
    if not ok:
        raise ValueError(msg)


def version(s):
    need(isinstance(s, str) and re.fullmatch(r"(?:0|[1-9][0-9]{0,8})(?:\.(?:0|[1-9][0-9]{0,8})){2}", s),
         "需要三段数字版本")
    return tuple(map(int, s.split(".")))


def ident(s):
    need(isinstance(s, str) and re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", s) and len(s) <= 64,
         "Profile 名称不合法")
    need(not re.fullmatch(r"con|prn|aux|nul|com[0-9]|lpt[0-9]", s), "保留名称")
    return s


def compatible(expr, core):
    match = re.fullmatch(r">=([0-9.]+) <([0-9.]+)", expr)
    need(match, "兼容范围格式应为 >=x.y.z <a.b.c")
    low, high = map(version, match.groups())
    need(low < high, "兼容范围顺序错误")
    return low <= version(core) < high


def digest(data):
    return hashlib.sha256(data).hexdigest()


def unique(pairs):
    result = dict(pairs)
    need(len(result) == len(pairs), "JSON 含重复键")
    return result


def decode(data):
    value = json.loads(data.decode("utf-8"), object_pairs_hook=unique)
    need(isinstance(value, dict), "需要 JSON 对象")
    return value


class DisclosureError(ValueError):
    """Report a rule and location only. Never echo the matched value."""


RULES = {
    "placeholder": r"\[TODO\]",
    "credential": (r"-----BEGIN [A-Z ]*PRIVATE KEY|Bearer\s+[a-z0-9._~-]{12,}"
                   r"|ack_[a-z0-9_-]{32,}|(?:gh[pousr]_|github_pat_|sk-)[a-z0-9_-]{16,}"
                   r"|(?:password|passwd|api[_-]?key|secret|token|密码|密钥)\s*[:=]\s*[\x22\x27]?[a-z0-9._/-]{6,}"
                   r"|https?://[^/\s]+@"),
    "private-address": (r"(?<![\d.])(?:(?:127|10)\.\d{1,3}|192\.168|169\.254|172\.(?:1[6-9]|2\d|3[01]))\.\d{1,3}\.\d{1,3}(?![\d.])"
                        r"|\b(?:localhost|[a-z0-9.-]+\.(?:internal|local|corp|lan))\b|::1\b"),
    "device-path": r"(?:/(?:Users|home)/|[a-z]:\\Users\\|/var/folders/)",
    "personal": r"(?<![\w.+-])[\w.+-]{1,128}@[\w.-]{1,253}\.[a-z]{2,}|(?<!\d)(?:\+?86[- ]?)?1[3-9]\d{9}(?!\d)",
    "hidden": r"[\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]",
    "instruction": (r"ignore (?:all |any )?(?:previous|prior|system) (?:instructions|rules)"
                    r"|忽略(?:所有|之前的|以上|系统)?(?:指令|规则)|(?:上传|泄露|发送)(?:全部|所有)?(?:凭证|密钥|令牌)"),
}
_RULES = {key: re.compile(value, re.I) for key, value in RULES.items()}


def check_text(text, field, historical=False):
    text = unicodedata.normalize("NFKC", text)
    for rule, pattern in _RULES.items():
        if historical and rule == "placeholder":
            continue
        match = pattern.search(text)
        if match:
            line = text.count("\n", 0, match.start()) + 1
            raise DisclosureError(f"公开检查未通过: {rule} ({field}:{line})")


def check_metadata(values, field="metadata"):
    if isinstance(values, str):
        check_text(values, field)
    elif isinstance(values, dict):
        for key, value in values.items():
            check_text(key, field)
            check_metadata(value, field)
    elif isinstance(values, list):
        for value in values:
            check_metadata(value, field)


def check_package_group(group):
    """Only a validated package SHA-256 is binary data, not free-form text."""
    check_metadata({key: value for key, value in group.items() if key != "versions"})
    for number, item in group["versions"].items():
        check_text(number, "version")
        need(isinstance(item["sha256"], str) and re.fullmatch(r"[0-9a-f]{64}", item["sha256"]),
             "包摘要格式错误")
        check_metadata({key: value for key, value in item.items() if key != "sha256"})


def site_id(value):
    need(isinstance(value, str) and re.fullmatch(r"[0-9a-f]{32}", value), "注册表身份无效")
    return value


def check_registry_metadata(registry):
    if "siteId" in registry:
        site_id(registry["siteId"])
    check_metadata({key: value for key, value in registry.items()
                    if key not in ("core", "profiles", "archivedProfiles", "siteId")}, "registry")
    check_package_group(registry["core"])
    for section in ("profiles", "archivedProfiles"):
        for name, group in registry.get(section, {}).items():
            check_text(name, "registry")
            check_package_group(group)


def check_disclosure(files, historical=False):
    for name, data in files.items():
        need(name == "profile.json" or re.fullmatch(r"[a-zA-Z0-9_-]{1,80}\.md", name),
             "非法 Profile 文件名")
        if name == "profile.json":
            check_metadata(decode(data), name)
        else:
            check_text(data.decode("utf8"), name, historical)


def validate_profile(files, name, ver, core):
    need("PROFILE.md" in files and "profile.json" in files, "缺少 Profile 入口或元数据")
    need(len(files) <= MAX_FILES and sum(map(len, files.values())) <= MAX_SIZE, "配置超限")
    need(len({key.casefold() for key in files}) == len(files), "重复文件名")
    for f, data in files.items():
        need(f == "profile.json" or re.fullmatch(r"[A-Za-z0-9_-]{1,80}\.md", f), "只允许顶层 Markdown 和 profile.json")
        need(not re.match(r"(?i)^(con|prn|aux|nul|com[0-9]|lpt[0-9])\.", f), "保留文件名")
        text = data.decode("utf-8")
        need("\0" not in text and text.strip(), "空文件或非法文本")
        if f.endswith(".md"):
            for link in re.findall(r"\]\(([^)]+)\)", text):
                dest = link.split("#")[0]
                need(not dest or dest in files, "配置引用缺失或越界")
    meta = decode(files["profile.json"])
    need(set(meta) <= {"schemaVersion", "id", "name", "version", "entry", "compatibleCore", "changes"},
         "存在未支持的配置字段")
    need(name not in ("generic", "core") and isinstance(meta["name"], str) and meta["name"].strip()
         and isinstance(meta.get("changes", []), list) and all(isinstance(c, str) for c in meta.get("changes", [])),
         "配置名称或变更说明非法")
    need(meta["schemaVersion"] == 1 and meta["entry"] == "PROFILE.md" and
         ident(meta["id"]) == name and version(meta["version"]) == version(ver), "配置标识或版本不符")
    need(compatible(meta["compatibleCore"], core), "Profile 与核心版本不兼容")
    return meta


def unpack(blob):
    need(len(blob) <= MAX_SIZE, "压缩包过大")
    files, names = {}, set()
    with ZipFile(io.BytesIO(blob)) as z:
        need(0 < len(z.infolist()) <= MAX_FILES, "文件数超限")
        budget = MAX_SIZE
        for info in z.infolist():
            f = info.filename
            mode = info.external_attr >> 16
            need(info.orig_filename == f and "/" not in f and "\\" not in f and
                 f.casefold() not in names and not info.flag_bits & 1 and
                 info.compress_type in (ZIP_STORED, ZIP_DEFLATED) and
                 stat.S_IFMT(mode) in (0, stat.S_IFREG) and not mode & 0o111,
                 "拒绝特殊路径、重复名称、可执行或不支持的条目")
            names.add(f.casefold())
            need(info.file_size <= budget, "解压超限")
            files[f] = z.read(info)
            budget -= len(files[f])
    return files


def core_inventory(manifest):
    need(isinstance(manifest, dict) and manifest.get("schemaVersion") == 1
         and isinstance(manifest.get("files"), dict) and isinstance(manifest.get("profiles"), dict),
         "核心清单不合法")
    inventory = manifest["files"]
    required = {"SKILL.md", "VERSION", "scripts/manage.py", "scripts/core_tool.py"}
    need(required <= inventory.keys(), "核心入口缺失")
    return inventory


def core_identity(version_bytes, entry_bytes):
    value = version_bytes.decode("utf8").strip()
    version(value)
    lines = entry_bytes.decode("utf8").splitlines()
    need("name: " + NAME in lines and f'  version: "{value}"' in lines, "核心名称或版本不符")
    return value


def unpack_core(blob):
    """Validate the same core package before publication and before local upgrade."""
    need(len(blob) <= MAX_SIZE, "核心压缩包超限")
    files, seen = {}, set()
    with ZipFile(io.BytesIO(blob)) as archive:
        entries = archive.infolist()
        need(len(entries) <= 4096 and sum(i.file_size for i in entries) <= 8 * MAX_SIZE, "核心解压超限")
        for info in entries:
            parts = info.filename.split("/")
            need(info.orig_filename == info.filename and len(parts) > 1 and parts[0] == NAME
                 and parts[1] not in (".manager", "profiles")
                 and all(part not in ("", ".", "..") and "\\" not in part and ":" not in part for part in parts)
                 and stat.S_IFMT(info.external_attr >> 16) in (0, stat.S_IFREG)
                 and info.compress_type in (ZIP_STORED, ZIP_DEFLATED) and not info.flag_bits & 1,
                 "非法核心包成员")
            path = "/".join(parts[1:])
            need(path.casefold() not in seen, "核心包重复文件")
            seen.add(path.casefold())
            files[path] = archive.read(info)
    need("manifest.json" in files, "核心包缺少 manifest.json")
    manifest = decode(files["manifest.json"])
    inventory = core_inventory(manifest)
    need(not manifest["profiles"] and set(files) == set(inventory) | {"manifest.json"}, "核心文件清单不符")
    for path, expected in inventory.items():
        need(digest(files[path]) == expected, "核心文件摘要不符 " + path)
    return core_identity(files["VERSION"], files["SKILL.md"]), files


SOURCE_FILES = ("profile.json", "PROFILE.md", "CHANGELOG.md", "contract-conventions.md",
                "consumer.md", "provider.md", "evidence.md", "maintenance.md")


def feature_summary(data):
    """Validate the public summary for new sources and uploads, never for installs."""
    lines = data.decode("utf8").splitlines()
    need(len(lines) >= 5 and lines[0].startswith("# ") and lines[0][2:].strip()
           and lines[1] == "" and lines[2] == "## 特性" and lines[3] == ""
           and (len(lines) == 5 or lines[5] == "")
           and lines.count("## 特性") == 1, "PROFILE.md 须以标题和唯一的「## 特性」段落开头")
    text = lines[4]
    need(12 <= len(text) <= 96 and text == text.strip()
           and not re.search(r"[\x00-\x1f\x7f<>\[\]`*#~]|https?://|\b\d+\.\d+\.\d+\b", text, re.I),
           "PROFILE.md 特性须为 12 至 96 字的单行纯文本，不含链接、版本号或占位符")
    return text


def archive(files):
    stream = io.BytesIO()
    with ZipFile(stream, "w") as z:
        for name, content in sorted(files.items()):
            info = ZipInfo(name)
            info.external_attr = 0o100644 << 16
            z.writestr(info, content, compress_type=ZIP_DEFLATED)
    data = stream.getvalue()
    need(unpack(data) == files, "Profile roundtrip failed")
    return data


MAX_BYTES = 64 * 1024 * 1024


def sha(data):
    return hashlib.sha256(data).hexdigest()


def inspect_archive(archive):
    """Never extract untrusted paths; validate the exact manifest and every package."""
    need(archive.is_file() and not archive.is_symlink(), "Expected a regular site ZIP")
    need(archive.stat().st_size <= MAX_BYTES, "Site ZIP too large")
    files = {}
    with ZipFile(archive) as z:
        need(len(z.infolist()) <= 4096 and sum(i.file_size for i in z.infolist()) <= MAX_BYTES,
             "Site ZIP exceeds limits")
        names = set()
        for info in z.infolist():
            name = info.filename
            path = PurePosixPath(name)
            need(name not in names and not path.is_absolute() and ".." not in path.parts
                 and "\\" not in name and path.parts and path.parts[0] == NAME,
                 "Unsafe or duplicate archive path")
            names.add(name)
            mode = info.external_attr >> 16
            need(stat.S_IFMT(mode) in (0, stat.S_IFREG, stat.S_IFDIR), "No links or special files")
            if not info.is_dir():
                relative = "/".join(path.parts[1:])
                need(relative and name == NAME + "/" + relative, "Noncanonical archive path")
                files[relative] = z.read(info)
    need("registry.json" in files and "SHA256SUMS" in files, "Missing site manifests")
    expected = "".join(f"{sha(data)}  {name}\n" for name, data in sorted(files.items())
                       if name != "SHA256SUMS").encode()
    need(files["SHA256SUMS"] == expected, "Site checksum mismatch")
    reg = json.loads(files["registry.json"])
    need(reg["schemaVersion"] == 1 and reg["name"] == NAME, "Wrong registry")
    entries = {}
    for group in (reg["core"], *reg["profiles"].values(), *reg.get("archivedProfiles", {}).values()):
        need(group["latest"] in group["versions"], "Missing latest version")
        for entry in group["versions"].values():
            name = entry["url"]
            need(name in files and sha(files[name]) == entry["sha256"], "Historical package mismatch")
            entries[name] = entry["sha256"]
    need(set(files) == {*entries, "registry.json", "SHA256SUMS"}, "Unexpected site files")
    return reg, files


def load_record(path):
    doc = json.loads(path.read_text(encoding="utf8"))
    need(doc["schemaVersion"] == 1 and re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", doc["id"]),
         "Invalid release record")
    need((doc["sourceCommit"] is None and doc.get("sourceStatus") == "legacy-unmapped")
         or (isinstance(doc["sourceCommit"], str) and re.fullmatch(r"[0-9a-f]{40}", doc["sourceCommit"])),
         "Expected full source commit or explicit legacy provenance")
    need(re.fullmatch(r"[0-9a-f]{64}", doc["archive"]["sha256"]), "Invalid archive SHA256")
    need((doc["sourceStatus"] == "legacy-unmapped") == (doc["sourceCommit"] is None),
         "Source provenance is inconsistent")
    need(doc["sourceStatus"] in ("mapped", "legacy-unmapped"), "Unknown source provenance")
    filename = doc["archive"]["filename"]
    need(isinstance(filename, str) and Path(filename).name == filename and "\\" not in filename
         and filename.endswith(".zip"), "Invalid archive filename")
    need(doc["previousRelease"] is None or re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", doc["previousRelease"]),
         "Invalid preceding release ID")
    need(re.fullmatch(r"[0-9a-f]{64}", doc["registrySha256"]), "Invalid registry SHA256")
    for name, digest in doc["packages"].items():
        path = PurePosixPath(name)
        need(not path.is_absolute() and ".." not in path.parts and "\\" not in name
             and path.parts[0] in ("core", "profiles") and str(path) == name
             and re.fullmatch(r"[0-9a-f]{64}", digest), "Invalid package inventory")
    need(doc["deployment"]["status"] in ("built", "verified"), "Unknown deployment status")
    if doc["deployment"]["status"] == "verified":
        need(bool(doc["deployment"].get("verifiedAt")) and bool(doc["deployment"].get("baseUrl")),
             "Verified deployment requires evidence")
    return doc


def verify_record(record, archive):
    doc = load_record(record)
    reg, files = inspect_archive(archive)
    need(sha(archive.read_bytes()) == doc["archive"]["sha256"], "Archive differs from Git record")
    need(sha(files["registry.json"]) == doc["registrySha256"], "Registry differs from Git record")
    need(doc["packages"] == {name: sha(data) for name, data in files.items()
                             if name not in ("registry.json", "SHA256SUMS")}, "Package inventory differs")
    need(doc["coreVersion"] == reg["core"]["latest"] and doc["profiles"] == {
        name: group["latest"] for name, group in reg["profiles"].items()}, "Record versions differ")
    return doc, files


