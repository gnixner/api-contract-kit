"""HTTPS-only management client. It never opens a volume or persists a token."""
import json
import re
import sys
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import build_opener, HTTPRedirectHandler, Request
from uuid import uuid4
from zipfile import BadZipFile

from . import ack_contract as contract
from .errors import EngineError, ValidationFailed
from .util import dumps


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise EngineError("管理接口禁止重定向")


WRITES = {"invite", "freeze", "issue", "revoke", "core-upgrade", "takedown", "withdraw-version", "role"}
COMMANDS = WRITES | {"accounts", "tokens", "request-status"}


def base_url(url):
    parts = urlsplit(url)
    if (parts.scheme != "https" or not parts.hostname or parts.username is not None or
            parts.password is not None or parts.query or parts.fragment or
            not re.fullmatch(r"/(?:[A-Za-z0-9_-]+/)*registry\.json", parts.path) or
            any(c.isspace() for c in url) or "\\" in url):
        raise ValidationFailed("需要无凭据的 HTTPS registry.json 地址")
    return url.rsplit("/", 1)[0] + "/api/v1/admin/"


def _id(value):
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", value or ""):
        raise ValidationFailed("目标 ID 无效")
    return value


def _key(value):
    if not re.fullmatch(r"[0-9a-f]{32}", value or ""):
        raise ValidationFailed("操作标识必须是 32 位小写十六进制")
    return value


def _action(args):
    cmd = args.command
    if cmd == "accounts":
        return "accounts", None
    if cmd == "tokens":
        return "tokens" + ("?" + urlencode({"account": _id(args.account)}) if args.account else ""), None
    if cmd == "request-status":
        return "requests/" + _key(args.request_id), None
    if cmd == "role":
        if args.confirm != args.account:
            raise ValidationFailed("角色变更须确认目标账号")
        return f"accounts/{_id(args.account)}/role", {"role": args.role, "confirm": args.confirm}
    if cmd == "invite":
        if args.admin:
            raise ValidationFailed("创建管理员仅限本地 CLI")
        body = {"label": args.label}
        if args.account_id:
            body["account"] = _id(args.account_id)
        return "accounts", body
    if cmd == "freeze":
        return f"accounts/{_id(args.account)}/status", {"status": "active" if args.unfreeze else "frozen"}
    if cmd == "issue":
        if args.namespace or (args.token and not getattr(args, "site", None)):
            raise ValidationFailed("远程管理仅签发账号级令牌")
        return "tokens", {"account": _id(args.account), "label": args.label}
    if cmd == "revoke":
        if (args.token and not getattr(args, "site", None)) or args.reason:
            raise ValidationFailed("远程撤销使用管理员令牌和目标令牌 ID")
        return f"tokens/{_id(args.token_id)}/revoke", {}
    if cmd == "core-upgrade":
        if not args.zip.is_file() or args.zip.is_symlink() or args.zip.stat().st_size > contract.MAX_SIZE:
            raise ValidationFailed("需要独立的核心 ZIP")
        data = args.zip.read_bytes()
        contract.unpack_core(data)
        return "core", data
    pid = _id(args.profile)
    if cmd == "withdraw-version":
        contract.version(args.version)
        if args.confirm != f"{pid}@{args.version}":
            raise ValidationFailed("请用 --confirm 确认 ID@版本")
        return f"profiles/{pid}/withdraw-version", {"version": args.version, "confirm": args.confirm}
    if args.hard and args.confirm != pid:
        raise ValidationFailed("永久下架须用 --confirm 确认 ID")
    body = {"hard": args.hard}
    if args.hard:
        body["confirm"] = args.confirm
    return f"profiles/{pid}/takedown", body


def request(args):
    base = base_url(args.registry)
    try:
        path, body = _action(args)
    except (ValueError, BadZipFile, OSError, TypeError, KeyError):
        raise ValidationFailed("管理参数或核心文件无效") from None
    token = getattr(args, "admin_token", None) or args.token
    if not re.fullmatch(r"ack_[a-zA-Z0-9_-]{64}", token or ""):
        raise ValidationFailed("需要有效管理员令牌")
    headers = {"Authorization": "Bearer " + token, "Cache-Control": "no-store"}
    payload = None
    if body is not None:
        key = _key(args.request_id or uuid4().hex)
        print(f"操作标识 {key}", file=sys.stderr, flush=True)
        headers["Idempotency-Key"] = key
        headers["Content-Type"] = "application/zip" if isinstance(body, bytes) else "application/json"
        payload = body if isinstance(body, bytes) else dumps(body)
    req = Request(base + path, data=payload, headers=headers)
    try:
        with build_opener(NoRedirect).open(req, timeout=60) as response:
            data = response.read(2 * 1024 * 1024 + 1)
            if response.status not in (200, 201) or len(data) > 2 * 1024 * 1024:
                raise EngineError("管理响应异常")
            result = json.loads(data, object_pairs_hook=contract.unique)
            if args.command in ("invite", "issue") or (args.command == "role" and args.role == "admin"):
                if not re.fullmatch(r"ack_[a-zA-Z0-9_-]{64}", result.get("token", "")):
                    raise EngineError("签发结果异常，请查询操作状态")
            return result
    except HTTPError as exc:
        with exc:
            try:
                code = contract.decode(exc.read(65536))["error"]["code"]
                if not re.fullmatch(r"[a-z_]{1,40}", code):
                    code = "error"
            except (ValueError, TypeError, KeyError):
                code = "error"
        raise EngineError(f"管理请求返回 HTTP {exc.code}", code) from None
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
        raise EngineError("网络、TLS 或响应异常，写操作请先查询操作标识") from None
