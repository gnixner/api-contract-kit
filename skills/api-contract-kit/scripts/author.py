"""Explicit Profile author operations and opt-in account credentials."""
import argparse
import getpass
import json
import os
from pathlib import Path
import re
import sys
import warnings
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, build_opener
from zipfile import BadZipFile

sys.dont_write_bytecode = True
import ack_credentials as credentials
import manage as m
import profile_tool
from ack_contract import check_metadata


def registry_address(args):
    url = m.registry_url(args.registry, args.allow_http)
    parts = urlsplit(url)
    m.need(parts.scheme == "https" or parts.hostname in ("127.0.0.1", "::1"),
           "作者操作只允许 HTTPS 或明确授权的本机回环 HTTP")
    m.need(re.fullmatch(r"/(?:[A-Za-z0-9._~-]+/)*registry\.json", parts.path)
           and not {"..", "."}.intersection(parts.path.split("/")), "清单路径无效")
    return url


def token(args):
    if args.site:
        return args.site_token
    value = os.environ.get("API_CONTRACT_KIT_TOKEN")
    if not value and sys.stdin.isatty() and sys.stderr.isatty():
        value = getpass.getpass("作者令牌：")
    m.need(value and re.fullmatch(r"ack_[A-Za-z0-9_-]{64}", value), "请在本机提供有效作者令牌")
    return value


def request(args, url, method, key=None, body=None, content_type="application/json"):
    headers = {"Authorization": "Bearer " + token(args), "Cache-Control": "no-store"}
    if key is not None:
        m.need(re.fullmatch(r"[!-~]{1,128}", key), "幂等键须为 1 至 128 个可见 ASCII 字符")
        headers["Idempotency-Key"] = key
        headers["Content-Type"] = content_type
    req = Request(url, data=body, method=method, headers=headers)
    try:
        with build_opener(m.NoRedirect).open(req, timeout=30) as response:
            m.need(response.status in (200, 201), "意外的响应状态")
            data = response.read(m.MAX_SIZE + 1)
            m.need(len(data) <= m.MAX_SIZE, "响应超限")
            return m.decode(data)
    except HTTPError as exc:
        with exc:
            try:
                code = m.decode(exc.read(65536))["error"]["code"]
            except (ValueError, TypeError, KeyError):
                code = ""
        if not isinstance(code, str) or not re.fullmatch(r"[a-z_]{1,40}", code):
            code = ""
        raise ValueError(f"HTTP {exc.code} {code}".strip()) from None


def inspect_zip(path):
    m.need(path.is_file() and not path.is_symlink() and path.stat().st_size <= m.MAX_SIZE,
           "请选择不超过 2 MiB 的独立 Profile ZIP")
    blob = path.read_bytes()
    files = m.unpack(blob)
    meta = profile_tool.validate_files(files)
    m.need(blob == profile_tool.archive(files), "请使用 profile_tool.py package 生成原始 ZIP")
    return blob, {"profile": meta["id"], "version": meta["version"], "sha256": m.digest(blob),
                  "compatibleCore": meta["compatibleCore"], "changes": meta.get("changes", [])}


def verify_download(registry, info, blob):
    group = m.registry(registry)["profiles"][info["profile"]]
    entry = group["versions"][info["version"]]
    m.need(entry["sha256"] == info["sha256"] and entry["compatibleCore"] == info["compatibleCore"],
           "清单与已确认的 ZIP 不一致")
    data = m.fetch(registry.rsplit("/", 1)[0] + "/" + entry["url"])
    m.need(data == blob, "公开下载与已确认的 ZIP 不一致")
    return {"verified": True, "latest": group["latest"], "status": group.get("status", "active")}


def package_operation(args, registry, api):
    blob, info = inspect_zip(args.zip)
    m.need(args.sha256 == info["sha256"], "ZIP 已变化，请重新核对摘要")
    if args.command == "verify":
        return {**info, **verify_download(registry, info, blob)}
    pid, version = info["profile"], info["version"]
    if args.command == "publish-version":
        m.need((args.id, args.version) == (pid, version), "目标 ID 或版本与 ZIP 不一致")
        method, path = "PUT", f"profiles/{pid}/versions/{version}"
    else:
        method, path = "POST", "profiles"
    current = m.registry(api + "registry")
    m.need(m.compatible(info["compatibleCore"], current["core"]["latest"]), "与服务端最新核心不兼容")
    result = request(args, api + path, method, args.key, blob, "application/zip")
    report = {**info, "operation": result.get("operation"), "generation": result.get("generation"),
              "unchanged": result.get("unchanged", False)}
    try:
        m.need(result["result"] == {"profile": pid, "version": version}, "返回的目标不一致")
        report.update(verify_download(registry, info, blob))
    except (ValueError, TypeError, KeyError, OSError):
        # Acknowledged writes must never be retried as a new operation after a failed read.
        report.update(verified=False, warning="已收到发布响应，公开下载未核实。请执行 verify，勿重新发布。")
    return report


def identifier(value):
    m.need(re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value), "账号或操作标识无效")
    return value


def run(args):
    m.require_installation()
    m.verify_core()
    command = args.command
    if command == "prepare":
        return inspect_zip(args.zip)[1]
    if command == "switch-site":
        m.need(sys.stdin.isatty() and sys.stderr.isatty(), "切换地址须在私有交互终端执行")
        registry, _, identity = credentials.load_site(args.site, args.credentials_dir, new_registry=args.registry)
        return {"site": args.site, "registry": registry, "siteId": identity["siteId"],
                "account": identity["account"]}
    if command == "configure-site":
        m.need(sys.stdin.isatty() and sys.stderr.isatty(), "配置凭据须在私有交互终端执行")
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            try:
                value = getpass.getpass("账号令牌：")
            except (getpass.GetPassWarning, OSError, EOFError):
                raise ValueError("无法安全读取账号令牌") from None
        return credentials.configure(args.site, args.registry, args.account, value,
                                     directory=args.credentials_dir, replace=args.replace)
    if args.site:
        registry, args.site_token, identity = credentials.load_site(args.site, args.credentials_dir)
        if command == "me":
            return identity
    else:
        registry = registry_address(args)
    api = registry.rsplit("/", 1)[0] + "/api/v1/"
    if command == "me":
        return request(args, api + "me", "GET")
    if command in ("publish", "publish-version", "verify"):
        return package_operation(args, registry, api)
    if command == "operation":
        return request(args, api + "operations/" + identifier(args.operation), "GET")
    pid = m.member({"id": args.id})["id"]
    url = api + "profiles/" + pid
    if command == "access":
        return request(args, url + "/access", "GET")
    if command in ("grant-access", "revoke-access"):
        path = url + "/access/" + identifier(args.account)
        if command == "revoke-access":
            return request(args, path, "DELETE", args.key)
        body = {"convertLegacy": True} if args.convert_legacy else {}
        return request(args, path, "PUT", args.key, json.dumps(body).encode())
    if command == "status":
        return request(args, url + "/status", "GET")
    if command == "delete":
        m.need(args.confirm == pid, "删除不可恢复，--confirm 须与目标 ID 完全一致")
        return request(args, url + "?confirm=true", "DELETE", args.key)
    if command in ("activate", "deprecate"):
        return request(args, url + "/" + command, "POST", args.key)
    if command == "revoke":
        return request(args, url + "/collaborators/" + identifier(args.token_id), "DELETE", args.key)
    if command == "grant":
        m.need(sys.stdin.isatty() and sys.stderr.isatty(), "签发令牌须由用户在私有交互终端执行")
        path = url + "/collaborators/" + identifier(args.account)
        body = json.dumps({"label": args.label}, ensure_ascii=False).encode()
        result = request(args, path, "PUT", args.key, body)
        value = result["token"]
        m.need(re.fullmatch(r"ack_[A-Za-z0-9_-]{64}", value), "签发结果异常，请核对并撤销")
        print("协作者令牌仅显示一次，请私下交付：" + value, file=sys.stderr)
        return {"tokenId": result["tokenId"]}
    fields = {"displayName": args.name, "description": args.description,
              "tags": args.tags, "maintainers": args.maintainers}
    changes = {key: value for key, value in fields.items() if value is not None}
    m.need(changes, "请指定要修改的展示字段")
    check_metadata(changes)
    return request(args, url + "/metadata", "PATCH", args.key, json.dumps(changes, ensure_ascii=False).encode())


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", required=True)
    setup = commands.add_parser("configure-site", allow_abbrev=False)
    setup.add_argument("site")
    setup.add_argument("--registry", required=True)
    setup.add_argument("--account", required=True)
    setup.add_argument("--credentials-dir", type=Path)
    setup.add_argument("--replace", action="store_true")
    switch = commands.add_parser("switch-site", allow_abbrev=False)
    switch.add_argument("site")
    switch.add_argument("--registry", required=True)
    switch.add_argument("--credentials-dir", type=Path)
    for action in ("prepare", "publish", "publish-version", "verify", "status", "operation",
                   "me", "access", "grant-access", "revoke-access",
                   "metadata", "grant", "revoke", "deprecate", "activate", "delete"):
        p = commands.add_parser(action, allow_abbrev=False)
        if action != "prepare":
            source = p.add_mutually_exclusive_group(required=True)
            source.add_argument("--registry")
            source.add_argument("--site")
            p.add_argument("--credentials-dir", type=Path)
            p.add_argument("--allow-http", action="store_true")
        if action not in ("prepare", "verify", "status", "operation", "access", "me"):
            p.add_argument("--key", required=True)
        if action not in ("prepare", "publish", "verify", "operation", "me"):
            p.add_argument("id")
        if action in ("prepare", "publish", "publish-version", "verify"):
            p.add_argument("zip", type=Path)
            if action != "prepare":
                p.add_argument("--sha256", required=True)
        if action == "publish-version":
            p.add_argument("--version", required=True)
        if action == "operation":
            p.add_argument("operation")
        if action == "metadata":
            p.add_argument("--name")
            p.add_argument("--description")
            p.add_argument("--tags", nargs="*")
            p.add_argument("--maintainers", nargs="*")
        if action in ("grant-access", "revoke-access"):
            p.add_argument("account")
        if action == "grant-access":
            p.add_argument("--convert-legacy", action="store_true")
        if action == "grant":
            p.add_argument("account")
            p.add_argument("--label", default="")
        if action == "revoke":
            p.add_argument("token_id")
        if action == "delete":
            p.add_argument("--confirm", required=True)
    args = parser.parse_args()
    if args.command not in ("configure-site", "switch-site", "prepare"):
        if args.site and args.allow_http:
            parser.error("站点凭据仅限 HTTPS")
        if args.credentials_dir is not None and not args.site:
            parser.error("--credentials-dir 须配合 --site")
    try:
        result = run(args)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 1 if result.get("verified") is False else 0
    except (OSError, KeyError, TypeError, ValueError, BadZipFile, RuntimeError) as exc:
        message = str(exc) if isinstance(exc, ValueError) else "请求或数据异常，请核对状态后再决定是否重试"
        parser.exit(1, "操作失败：" + message + "\n")


if __name__ == "__main__":
    sys.exit(main())
