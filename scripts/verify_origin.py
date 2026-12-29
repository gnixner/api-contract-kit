"""Read-only acceptance for a deployed Registry and Site. Never install or publish."""
import argparse
import json
from pathlib import Path
import re
import ssl
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import build_opener, Request
from zipfile import BadZipFile

from package_skill import manage
import ack_contract as contract


class OriginError(ValueError):
    """Only fixed, operator-facing messages may cross the CLI boundary."""


def trusted_packages(args):
    """Require an independent, complete set of immutable package bytes."""
    expected = {}
    if args.record:
        record, _ = contract.verify_record(args.record, args.archive)
        expected.update(record["packages"])
    for kind, paths in (("core", args.core_zip), ("profile", args.profile_zip)):
        for path in paths:
            contract.need(path.is_file() and not path.is_symlink(), "需要独立的本地 ZIP")
            contract.need(path.stat().st_size <= contract.MAX_SIZE, "本地 ZIP 超限")
            data = path.read_bytes()
            if kind == "core":
                version, _ = contract.unpack_core(data)
                name = f"core/{version}/{contract.NAME}-{version}.zip"
            else:
                files = contract.unpack(data)
                contract.check_disclosure(files)
                meta = contract.decode(files["profile.json"])
                pid, version = contract.ident(meta["id"]), meta["version"]
                contract.version(version)
                name = f"profiles/{pid}/{version}/{pid}-{version}.zip"
            digest = contract.digest(data)
            contract.need(expected.setdefault(name, digest) == digest, "同版本可信包冲突")
    contract.need(expected, "缺少独立可信包")
    return expected


def origin(url, allow_http):
    manage.registry_url(url, allow_http)
    parts = urlsplit(url)
    contract.need(not parts.query and not parts.fragment and
                  re.fullmatch(r"/(?:[a-zA-Z0-9_-]+/)*registry\.json", parts.path),
                  "需要规范的注册表路径")
    return url.rsplit("/", 1)[0] + "/"


def read(base, path, limit=16 * 1024 * 1024, html=False, immutable=False, gone=False):
    request = Request(base + path, headers={"Cache-Control": "no-cache", "Accept-Encoding": "identity"})
    try:
        with build_opener(manage.NoRedirect).open(request, timeout=10) as response:
            contract.need(not gone and response.status == 200, "预期 410 的历史包仍可下载" if gone else "预期 HTTP 200")
            cache = response.headers.get("Cache-Control", "").lower().split(",")
            policy = set(map(str.strip, cache))
            if immutable:
                contract.need("immutable" in policy and "public" in policy, "静态资源缓存策略不符")
            else:
                contract.need("no-store" in policy, "缺少 no-store")
            if html:
                contract.need(response.headers.get_content_type() == "text/html", "页面类型不符")
            data = response.read(limit + 1)
            contract.need(0 < len(data) <= limit, "响应为空或超限")
            return data
    except HTTPError as exc:
        exc.close()
        if gone and exc.code == 410:
            contract.need("no-store" in exc.headers.get("Cache-Control", "").lower(), "410 缺少 no-store")
            return b""
        raise OriginError(f"下载失败 HTTP {exc.code}") from None
    except (URLError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        if isinstance(reason, ssl.SSLError):
            raise OriginError("TLS 或证书校验失败") from None
        raise OriginError("网络不可达或请求超时") from None


def inventory(registry):
    contract.need(registry["schemaVersion"] == 1 and registry["name"] == contract.NAME, "注册表版本不符")
    contract.check_registry_metadata(registry)
    profiles = registry["profiles"]
    archived = registry.get("archivedProfiles", {})
    contract.need(not profiles.keys() & archived.keys(), "活动与归档 ID 冲突")
    for pid, move in registry.get("replacements", {}).items():
        contract.need(contract.ident(pid) not in profiles and move["replacement"] in profiles, "迁移关系无效")
    packages = {}
    for pid, group in [("core", registry["core"]), *profiles.items(), *archived.items()]:
        if group is not registry["core"]:
            contract.need(contract.ident(pid) not in ("core", "generic"), "保留 ID")
        versions = group["versions"]
        contract.need(versions and group["latest"] == max(versions, key=contract.version), "最新版本不符")
        for version, entry in versions.items():
            prefix = "core" if pid == "core" else "profiles/" + pid
            name = contract.NAME if pid == "core" else pid
            path = f"{prefix}/{version}/{name}-{version}.zip"
            contract.need(entry["url"] == path and path not in packages, "包路径错误或重复")
            packages[path] = entry["sha256"]
    return packages


def verify_catalog(registry, catalog):
    profiles = registry["profiles"]
    contract.need(catalog.get("siteId") == registry.get("siteId"), "目录站点身份不一致")
    contract.need(re.fullmatch(r"[0-9]{6,}", catalog["generation"]), "代次格式不符")
    contract.need(catalog["schemaVersion"] == 1 and catalog["core"]["version"] == registry["core"]["latest"]
                  and catalog["replacements"] == registry.get("replacements", {}), "目录与注册表不一致")
    items = {item["id"]: item for item in catalog["profiles"]}
    contract.need(items.keys() == profiles.keys() and len(items) == len(catalog["profiles"])
                  and not items.keys() & set(catalog["deleted"]), "目录 ID 不符")
    for pid, item in items.items():
        group = profiles[pid]
        contract.need(item["latest"] == group["latest"] and item["versions"] == group["versions"]
                      and item["status"] == group.get("status", "active"), "目录版本或状态不符")
        contract.check_package_group({key: value for key, value in item.items() if key != "docs"})
    return items


def verify_page(base, pid, version, files, item):
    route = "core/" if pid == "core" else f"profiles/{pid}/"
    entry = "SKILL.md" if pid == "core" else "PROFILE.md"
    page = contract.decode(read(base, "api/v1/page-data?" + urlencode({"route": route})))
    name = "docs/usage.md" if pid == "core" and "docs/usage.md" in files else entry
    contract.need(page["name"] == name and page["text"].encode() == files[name], "指南预览与 ZIP 不符")
    contract.need(page["listing"] == {"version": version, "files": sorted(files)}, "文件目录与 ZIP 不符")
    if pid == "core":
        contract.need(item["docs"] == {entry: files[entry].decode()}, "核心目录正文不符")
    else:
        contract.need(page["package"]["author"] == item["author"] and
                      page["package"]["maintainers"] == item["maintainers"], "页面署名不符")
        docs = {key: value.decode() for key, value in files.items() if key.endswith(".md")}
        contract.need(item["docs"].keys() == docs.keys(), "目录文档不完整")
        for key, excerpt in item["docs"].items():
            contract.need(excerpt == docs[key] or (key in item["truncated"] and docs[key].startswith(excerpt)),
                          "目录文档与 ZIP 不符")
    source = contract.decode(read(base, f"api/v1/files/{pid}/{version}?file={entry}"))
    contract.need(source["file"] == entry and source["text"].encode() == files[entry], "源码与 ZIP 不符")


def frontend_files(folder):
    """Only accept paths from the trusted build, never URLs from the live page."""
    if folder is None:
        return {}
    assets = folder / "assets"
    contract.need(assets.is_dir() and not assets.is_symlink(), "缺少可信前端资源目录")
    names = ["geist-license.txt", "third-party-licenses.txt"]
    for path in sorted(assets.iterdir()):
        contract.need(re.fullmatch(r"[A-Za-z0-9_-]+-[A-Za-z0-9_-]{8}\.(?:js|css|woff2)", path.name),
                      "不支持的前端资源")
        names.append("assets/" + path.name)
    contract.need(any(name.endswith(".js") for name in names) and any(name.endswith(".css") for name in names),
                  "前端构建不完整")
    result = {}
    for name in names:
        path = folder / name
        contract.need(path.is_file() and not path.is_symlink(), "前端文件缺失或为链接")
        result[name] = contract.digest(path.read_bytes())
    return result


def verify(base, expected, license_bytes=None, frontend=None, *, retired=()):
    raw = read(base, "registry.json", contract.MAX_SIZE)
    registry = contract.decode(raw)
    packages = inventory(registry)
    retired = set(retired)
    contract.need(retired <= expected.keys() and all(path.startswith("profiles/") for path in retired),
                  "停发路径须来自可信 Profile 包集")
    active = {path: sha for path, sha in expected.items() if path not in retired}
    contract.need(packages == active, "线上包集合或摘要与独立可信材料不符")
    for path in sorted(retired):
        read(base, path, gone=True)
    sums = dict(packages, **{"registry.json": contract.digest(raw)})
    expected_sums = "".join(f"{sums[k]}  {k}\n" for k in sorted(sums)).encode()
    contract.need(read(base, "SHA256SUMS") == expected_sums, "SHA256SUMS 不符")
    catalog_raw = read(base, "catalog.json")
    catalog = contract.decode(catalog_raw)
    items = verify_catalog(registry, catalog)
    contract.need(not packages.keys() & set(catalog["withdrawn"]), "撤回包仍在下载清单")
    if license_bytes is not None:
        contract.need(read(base, "LICENSE", 65536) == license_bytes, "许可文件不符")
    for name, digest in (frontend or {}).items():
        data = read(base, name, immutable=name.startswith("assets/"))
        contract.need(contract.digest(data) == digest, "前端资源或第三方许可不符")
    pages = ["", "core/", "profiles/", *(f"profiles/{pid}/" for pid in items)]
    for route in pages:
        html = read(base, route, html=True)
        prefix = urlsplit(base).path.encode()
        contract.need(b"<html" in html.lower() and b"<main" in html.lower() and
                      b'<base href="' + prefix + b'">' in html, "站点页面或路径前缀不符")
        if frontend:
            refs = re.findall(rb'(?:src|href)="\./(assets/[^"]+)"', html)
            contract.need(refs and all(ref.decode() in frontend for ref in refs), "页面引用了未知资源")
    for path, digest in packages.items():
        data = read(base, path, contract.MAX_SIZE)
        contract.need(contract.digest(data) == digest, "下载包摘要不符")
        if path.startswith("core/"):
            _, version, _ = path.split("/")
            actual, files = contract.unpack_core(data)
            contract.need(actual == version, "核心版本不符")
            if version == registry["core"]["latest"]:
                verify_page(base, "core", version, files, catalog["core"])
        else:
            _, pid, version, _ = path.split("/")
            files = contract.unpack(data)
            contract.check_disclosure(files, historical=True)
            meta = contract.decode(files["profile.json"])
            group = registry["profiles"].get(pid) or registry["archivedProfiles"][pid]
            entry = group["versions"][version]
            contract.need((meta["id"], meta["version"], meta["compatibleCore"]) ==
                          (pid, version, entry["compatibleCore"]), "Profile 元数据不符")
            if pid in items and version == group["latest"]:
                verify_page(base, pid, version, files, items[pid])
    contract.need(read(base, "registry.json", contract.MAX_SIZE) == raw and
                  read(base, "catalog.json") == catalog_raw, "核验期间代次变化，请重新检查")
    return {"generation": catalog["generation"], "packages": len(packages), "pages": len(pages),
            "retiredChecked": len(retired),
            "profiles": len(items), "archived": len(registry.get("archivedProfiles", {})),
            "siteId": registry.get("siteId"), "registrySha256": contract.digest(raw), "catalogSha256": contract.digest(catalog_raw)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--registry", action="append", required=True, help="完整 registry.json 地址，可重复")
    parser.add_argument("--allow-http", action="store_true", help="明确允许受信内网 HTTP")
    parser.add_argument("--record", type=Path)
    parser.add_argument("--archive", type=Path)
    parser.add_argument("--core-zip", type=Path, action="append", default=[])
    parser.add_argument("--profile-zip", type=Path, action="append", default=[])
    parser.add_argument("--retired", action="append", default=[], help="可信材料中已撤回或删除的相对 ZIP 路径，可重复")
    parser.add_argument("--license", type=Path, help="独立许可文件，用于核对站点 LICENSE")
    parser.add_argument("--site-dist", type=Path, help="可信前端构建目录，核对资源及第三方许可")
    args = parser.parse_args()
    if bool(args.record) != bool(args.archive):
        parser.error("--record 和 --archive 必须配对")
    try:
        bases = [origin(url, args.allow_http) for url in args.registry]
        expected = trusted_packages(args)
        license_bytes = args.license.read_bytes() if args.license else None
        frontend = frontend_files(args.site_dist)
        reports = [verify(base, expected, license_bytes, frontend, retired=args.retired) for base in bases]
        contract.need(all(item == reports[0] for item in reports), "入口清单或目录不一致")
        print(json.dumps({"origins": len(bases), "licenseChecked": args.license is not None,
                          "frontendFiles": len(frontend), **reports[0]}))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError, BadZipFile) as exc:
        # A server response, URL or local file path may contain private material.
        if isinstance(exc, OriginError):
            reason = str(exc)
        elif isinstance(exc, contract.DisclosureError):
            reason = "公开内容检查失败"
        elif isinstance(exc, OSError):
            reason = "本地可信材料不可读"
        else:
            reason = "可信材料、站点内容或协议校验失败"
            if type(exc) is ValueError and re.fullmatch(r"[\u4e00-\u9fffA-Za-z0-9 ，-]+", str(exc)):
                reason = str(exc)
        parser.exit(1, f"源站核验失败：{reason}\n")


if __name__ == "__main__":
    main()
