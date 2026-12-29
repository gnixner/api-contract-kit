"""Loopback HTTP service. Terminate TLS at the reverse proxy."""
import argparse
from collections import deque
from functools import lru_cache
import gzip
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import re
import socket
import sqlite3
import threading
import time
from urllib.parse import parse_qs, urlsplit
from zipfile import ZipFile, BadZipFile
from io import BytesIO

from .engine import Engine
from . import ack_contract as contract
from .errors import (EngineError, Forbidden, Gone, NotFound, PayloadTooLarge,
                     Unauthorized, Unavailable, ValidationFailed)
from .util import digest, dumps


class Server(ThreadingHTTPServer):
    request_queue_size = 32

    def __init__(self, address, engine, prefix="/", rate=30, frontend=None, admin_api=False):
        self.admin_api = admin_api
        self.frontend = frontend
        self.engine = engine
        self.prefix = "/" + prefix.strip("/") + "/" if prefix.strip("/") else "/"
        self.rate = rate
        self.requests = {}
        self.mutex = threading.Lock()
        self.slots = threading.BoundedSemaphore(16)
        super().__init__(address, Handler)

    def process_request(self, request, address):
        if not self.slots.acquire(False):
            request.close()
            return
        try:
            super().process_request(request, address)
        except Exception:
            self.slots.release()
            raise

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self.slots.release()

    def limit(self, account):
        with self.mutex:
            now = time.monotonic()
            recent = self.requests.setdefault(account, deque())
            while recent and recent[0] <= now - 60:
                recent.popleft()
            if len(recent) >= self.rate:
                raise Unavailable("写请求过于频繁")
            recent.append(now)


def bad(message):
    return EngineError(message, "bad_request", 400)


@lru_cache(maxsize=32)
def compressed_asset(data):
    return gzip.compress(data, compresslevel=6, mtime=0)


class Handler(BaseHTTPRequestHandler):
    timeout = 10
    server_version = "registryd"
    sys_version = ""

    def log_message(self, *args):
        pass

    def send_data(self, status, data, kind="application/json", *, asset=False):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Cache-Control", "public, max-age=31536000, immutable" if asset else "no-store")
        if asset and kind.startswith(("text/javascript", "text/css")):
            self.send_header("Vary", "Accept-Encoding")
            if "gzip" in (part.strip() for part in self.headers.get("Accept-Encoding", "").split(",")):
                data = compressed_asset(data)
                self.send_header("Content-Encoding", "gzip")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; object-src 'none'; base-uri 'self'; frame-ancestors 'none'")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def dispatch(self):
        try:
            url = urlsplit(self.path)
            if not url.path.startswith(self.server.prefix) or url.netloc:
                raise NotFound("路径不存在")
            path = url.path[len(self.server.prefix):]
            if path.startswith("api/v1/"):
                status, body = self.api(path[7:], url.query)
                self.send_data(status, dumps(body))
            elif self.command in ("GET", "HEAD"):
                data, kind = self.public(path, url.query)
                hashed = re.fullmatch(r"assets/[a-zA-Z0-9_-]+-[a-zA-Z0-9_-]{8}\.(?:js|css|woff2)", path)
                self.send_data(200, data, kind, asset=bool(hashed))
            else:
                raise NotFound("路径不存在")
        except EngineError as exc:
            self.send_data(exc.status, exc.body().encode())
        except (ValueError, KeyError, TypeError, RecursionError):
            self.send_data(400, bad("请求格式错误").body().encode())
        except (OSError, sqlite3.Error):
            self.send_data(503, Unavailable("服务暂不可用").body().encode())

    do_GET = do_HEAD = do_POST = do_PUT = do_PATCH = do_DELETE = dispatch

    def page_data(self, path, query, snapshot):
        volume = self.server.engine.volume
        from .catalog import package_files
        route = path.rstrip("/")
        data = {}
        params = parse_qs(query)
        version = params.get("version", [None])[0]
        browsing = params.get("view") == ["files"]
        section = "home" if route in ("", "index.html") else "detail"
        if section == "home" or route in ("core", "profiles"):
            package = json.loads((snapshot / "registry.json").read_bytes())["core"]
        else:
            package = None
        if route == "profiles" or route.startswith("profiles/"):
            catalog = json.loads((snapshot / "catalog.json").read_bytes())
        if route == "profiles":
            section = "directory"
            data["cards"] = []
            for item in catalog["profiles"]:
                data["cards"].append({key: item[key] for key in ("id", "name", "latest", "status")})
        elif route == "core" or route.startswith("profiles/"):
            core = route == "core"
            pid = "core" if core else route.split("/")[1]
            item = None if core else next((p for p in catalog["profiles"] if p["id"] == pid), None)
            data["core"] = core
            if core or item:
                default = "SKILL.md" if core else "PROFILE.md"
                guide = "docs/usage.md" if core else default
                name = params.get("file" if browsing else "doc", [default if browsing else guide])[0]
                if not browsing and core and name != "SKILL.md" and not re.fullmatch(
                        r"(?:docs|references|assets)/[a-z0-9-]+\.md", name):
                    raise NotFound("文档不存在")
                if not browsing and not name.endswith(".md"):
                    raise NotFound("文档不存在")
                try:
                    text, listing = package_files(volume, snapshot, pid, version, name,
                                                  include_listing=True)
                except NotFound:
                    if not core or name != guide or "doc" in params or browsing:
                        raise
                    name = default
                    text, listing = package_files(volume, snapshot, pid, version, name,
                                                  include_listing=True)
                if item:
                    package = {key: item[key] for key in ("id", "name", "author", "status", "latest", "versions")}
                    package["maintainers"] = item.get("maintainers", [])
                data.update(name=name, text=text, listing=listing, browsing=browsing)
            elif pid in catalog["replacements"]:
                data["replacement"] = catalog["replacements"][pid]["replacement"]
            else:
                data["deleted"] = pid in catalog["deleted"]
                data["unavailable"] = any(url.startswith(f"profiles/{pid}/")
                                          for url in catalog.get("withdrawn", []))
        return dict(data, section=section, package=package)

    def public(self, path, query=""):
        engine = self.server.engine
        volume = engine.volume
        current = volume.read_current()
        if not current:
            raise Unavailable("尚未导入核心")
        snap = volume.snapshot_dir(current)
        if self.server.frontend:
            response = self.server.frontend(path, query, self.server.prefix, self.public)
            if response is not None:
                return response
        if path == "api/v1/page-data":
            route = parse_qs(query, keep_blank_values=True).get("route", [""])[0]
            if not re.fullmatch(r"(?:index\.html|core|profiles(?:/[a-z0-9]+(?:-[a-z0-9]+)*)?)?/?", route):
                raise NotFound("未知页面")
            return dumps(self.page_data(route, query, snap)), "application/json"
        if path in ("registry.json", "catalog.json", "SHA256SUMS"):
            return (snap / path).read_bytes(), "text/plain" if path == "SHA256SUMS" else "application/json"
        manifest = volume.read_manifest(current)
        if path.startswith("docs/"):
            from .catalog import document
            return document(volume, volume.read_registry(current), path), "text/plain; charset=utf-8"
        if path in manifest["packages"]:
            data = (volume.packages / path).read_bytes()
            if digest(data) != manifest["packages"][path]:
                raise Unavailable("包校验失败")
            return data, "application/zip"
        if path in manifest.get("deleted", []):
            raise Gone("配置已删除")
        raise NotFound("资源不存在")

    def body(self, zip_upload, *, core=False):
        lengths = self.headers.get_all("Content-Length", [])
        if self.headers.get("Transfer-Encoding") or len(lengths) > 1:
            raise bad("请求长度无效")
        length = lengths[0] if lengths else "0"
        if not re.fullmatch("[0-9]{1,10}", length):
            raise bad("请求长度无效")
        size = int(length)
        if size > (2 * 1024 * 1024 if zip_upload else 65536):
            raise PayloadTooLarge("请求体超限")
        kind = "application/zip" if zip_upload else "application/json"
        if size and self.headers.get_content_type() != kind:
            raise bad("Content-Type 错误")
        data = self.rfile.read(size)
        if len(data) != size:
            raise bad("请求体不完整")
        if core:
            return data
        if zip_upload:
            try:
                with ZipFile(BytesIO(data)) as archive:
                    entries = archive.infolist()
                    if len(entries) > 48 or sum(e.file_size for e in entries) > 2097152:
                        raise PayloadTooLarge("解压超限")
            except BadZipFile as exc:
                raise ValidationFailed("无效 ZIP") from exc
            return data
        obj = json.loads(data or b"{}", object_pairs_hook=contract.unique)
        if not isinstance(obj, dict):
            raise bad("需要 JSON 对象")
        return obj

    def admin_api(self, actor, parts, query):
        engine = self.server.engine
        engine.require_admin(actor)
        if self.command in ("GET", "HEAD"):
            if parts == ["tokens"]:
                params = parse_qs(query, keep_blank_values=True)
                if set(params) - {"account"} or ("account" in params and
                                                  (len(params["account"]) != 1 or not params["account"][0])):
                    raise bad("账号过滤条件无效")
                return 200, engine.tokens(actor, params.get("account", [None])[0])
            if not query and parts == ["accounts"]:
                return 200, engine.accounts(actor)
            if not query and len(parts) == 2 and parts[0] == "requests" and re.fullmatch(r"[a-f0-9]{32}", parts[1]):
                return 200, engine.admin_request(actor, parts[1])
            raise NotFound("管理接口不存在")
        if self.command != "POST" or query:
            raise NotFound("管理接口不存在")
        key = self.headers.get("Idempotency-Key", "")
        if len(self.headers.get_all("Idempotency-Key", [])) != 1 or not re.fullmatch(r"[a-f0-9]{32}", key):
            raise bad("管理操作须使用 32 位十六进制标识")
        self.server.limit(actor.account_id)
        core = parts == ["core"]
        body = self.body(core, core=core)
        request_hash = digest(dumps(["POST", "admin", parts, digest(body) if core else body]))
        opts = dict(idem_key=key, request_hash=request_hash)
        if core:
            return 200, engine.core_upgrade(actor, body, **opts)
        if parts == ["accounts"] or parts == ["tokens"]:
            return self.admin_issue(actor, parts[0], body, opts)
        if len(parts) != 3 or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", parts[1]):
            raise NotFound("管理接口不存在")
        group, target, action = parts
        if (group, action) == ("accounts", "role"):
            if set(body) != {"role", "confirm"} or body["confirm"] != target:
                raise ValidationFailed("角色变更须确认目标账号")
            result = engine.set_role(actor, target, body["role"], **opts)
            return (201 if "token" in result else 200), result
        if (group, action) == ("accounts", "status"):
            if set(body) != {"status"} or body["status"] not in ("active", "frozen"):
                raise bad("账号状态无效")
            engine.set_account_status(actor, target, body["status"], **opts)
            return 200, {"account": target, "status": body["status"]}
        if (group, action) == ("tokens", "revoke"):
            if body:
                raise bad("撤销请求不接受附加字段")
            engine.revoke_token(actor, target, **opts)
            return 200, {"revoked": target}
        if group == "profiles":
            if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", target):
                raise bad("配置 ID 无效")
            return self.admin_profile(actor, target, action, body, opts)
        raise NotFound("管理接口不存在")

    def admin_issue(self, actor, resource, body, opts):
        if set(body) - {"account", "label"} or not all(isinstance(v, str) for v in body.values()):
            raise bad("账号或标签无效")
        account, label = body.get("account"), body.get("label", "")
        if account is not None and not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", account):
            raise bad("账号 ID 无效")
        if resource == "accounts":
            if not label.strip():
                raise bad("需要作者显示名")
            account, token = self.server.engine.create_account(actor, label, account_id=account, **opts)
            token_id = self.server.engine.admin_request(actor, opts["idem_key"])["result"]["tokenId"]
        else:
            if not account:
                raise bad("需要账号 ID")
            try:
                contract.check_metadata(label, "label")
            except contract.DisclosureError as exc:
                raise ValidationFailed(str(exc), "privacy_violation") from exc
            token_id, token = self.server.engine.issue_token(actor, account, label=label, **opts)
        return 201, {"account": account, "tokenId": token_id, "token": token}

    def admin_profile(self, actor, pid, action, body, opts):
        engine = self.server.engine
        if action == "takedown":
            hard = body.get("hard", False)
            if type(hard) is not bool or set(body) - {"hard", "confirm"} or ("confirm" in body and not hard):
                raise bad("下架参数无效")
            if hard and body.get("confirm") != pid:
                raise ValidationFailed("永久下架须确认目标 ID")
            return 200, engine.takedown(actor, pid, hard, **opts)
        if action == "withdraw-version":
            if set(body) != {"version", "confirm"} or body["confirm"] != f"{pid}@{body['version']}":
                raise ValidationFailed("永久撤回须确认 ID 和版本")
            return 200, engine.withdraw_version(actor, pid, body["version"], **opts)
        raise NotFound("管理接口不存在")

    def api(self, path, query):
        engine = self.server.engine
        method = self.command
        if method in ("GET", "HEAD") and path == "page-data":
            return 200, json.loads(self.public("api/v1/page-data", query)[0])
        if method in ("GET", "HEAD") and path in ("registry", "catalog"):
            return 200, json.loads(self.public(path + ".json")[0])
        if method in ("GET", "HEAD") and path.startswith("files/"):
            from .catalog import package_files
            match = re.fullmatch(r"files/(core|[a-z0-9]+(?:-[a-z0-9]+)*)/([0-9]+\.[0-9]+\.[0-9]+)", path)
            if not match:
                raise NotFound("文件地址无效")
            pid, version = match.groups()
            volume = engine.volume
            current = volume.read_current()
            if not current:
                raise Unavailable("尚未导入核心")
            filename = parse_qs(query, keep_blank_values=True).get("file", [None])[0]
            result = package_files(volume, volume.snapshot_dir(current), pid, version, filename)
            return 200, result if filename is None else {"file": filename, "text": result}
        if path.startswith("admin/") and not self.server.admin_api:
            raise NotFound("管理接口未启用")
        if len(self.headers.get_all("Authorization", [])) != 1:
            raise Unauthorized("需要唯一的 Bearer 令牌")
        auth = self.headers.get("Authorization", "")
        if not auth.startswith("Bearer "):
            raise Unauthorized("需要 Bearer 令牌")
        actor = engine.authenticate(auth[7:])
        parts = path.split("/")
        if parts[0] == "admin":
            return self.admin_api(actor, parts[1:], query)
        if method in ("GET", "HEAD"):
            if path == "me" and not query:
                return 200, engine.identity(actor, admin_api=self.server.admin_api)
            if len(parts) == 3 and parts[0] == "profiles" and parts[2] == "access" and not query:
                return 200, engine.access(actor, parts[1])
            if len(parts) == 2 and parts[0] == "operations":
                op = engine.get_operation(actor, parts[1])
                result = op["response"] if op["status"] == "done" else None
                return 200, {"status": op["status"], "generation": op["target_generation"],
                             "result": result, "error": op["error"]}
            if len(parts) == 3 and parts[0] == "profiles" and parts[2] == "status":
                return 200, engine.profile_status(actor, parts[1])
            raise NotFound("接口不存在")
        key = self.headers.get("Idempotency-Key", "")
        if len(self.headers.get_all("Idempotency-Key", [])) != 1 or not re.fullmatch(r"[!-~]{1,128}", key):
            raise bad("缺少有效幂等键")
        self.server.limit(actor.account_id)
        if parts[0] != "profiles":
            raise NotFound("接口不存在")
        create = method == "POST" and len(parts) == 1
        version = method == "PUT" and len(parts) == 4 and parts[2] == "versions"
        body = self.body(create or version)
        request_hash = digest(dumps([method, path, query, digest(body) if isinstance(body, bytes) else body]))
        opts = dict(idem_key=key, request_hash=request_hash)
        if create:
            with engine.session() as (_, store):
                prior = store.find_idempotent(actor.account_id, key)
            result = engine.publish(actor, body, **opts)
            return (200 if prior else 201), result
        if len(parts) < 2:
            raise NotFound("接口不存在")
        pid = contract.ident(parts[1])
        if version:
            return 200, engine.publish_version(actor, pid, parts[3], body, **opts)
        if len(parts) == 2 and method == "DELETE":
            return 200, engine.delete(actor, pid, confirm=query == "confirm=true", **opts)
        if len(parts) == 3:
            if method == "POST" and parts[2] in ("activate", "deprecate"):
                fn = engine.activate if parts[2] == "activate" else engine.deprecate
                return 200, fn(actor, pid, **opts)
            if method == "PATCH" and parts[2] == "metadata":
                if not body or set(body) - {"displayName", "description", "tags", "maintainers"} or None in body.values():
                    raise bad("展示字段无效")
                return 200, engine.update_metadata(actor, pid, body.get("displayName"),
                                                   body.get("description"), body.get("tags"),
                                                   maintainers=body.get("maintainers"), **opts)
        if len(parts) == 4 and parts[2] == "access" and method in ("PUT", "DELETE"):
            account = parts[3]
            if query or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", account):
                raise bad("目标账号无效")
            if set(body) - {"convertLegacy"} or type(body.get("convertLegacy", False)) is not bool:
                raise bad("授权参数无效")
            if method == "DELETE" and body:
                raise bad("撤销授权不接受附加参数")
            return 200, engine.set_access(actor, pid, account, method == "PUT",
                                          convert_legacy=body.get("convertLegacy", False), **opts)
        if len(parts) == 4 and parts[2] == "collaborators":
            if method == "PUT":
                label = body.get("label", "")
                if not isinstance(label, str) or set(body) - {"label"}:
                    raise bad("标签错误")
                token_id, token = engine.issue_token(actor, parts[3], pid, label, **opts)
                return 201, {"tokenId": token_id, "token": token}
            if method == "DELETE":
                engine.revoke_token(actor, parts[3], namespace=pid, **opts)
                return 200, {"revoked": parts[3]}
        raise NotFound("接口不存在")


def main(frontend=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--volume", required=True)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--prefix", default="/")
    parser.add_argument("--rate", type=int, default=30)
    parser.add_argument("--admin-api", action=argparse.BooleanOptionalAction, default=False,
                        help="启用独立管理员接口，仅用于受信 HTTPS 反代")
    args = parser.parse_args()
    engine = Engine(args.volume).open()
    with Server((args.host, args.port), engine, args.prefix, args.rate, frontend, admin_api=args.admin_api) as server:
        server.serve_forever()


if __name__ == "__main__":
    main()
