"""Explicit, per-site account credentials for the author and remote administration CLIs."""
import csv
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import stat
import subprocess
from tempfile import NamedTemporaryFile, TemporaryDirectory
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import build_opener, HTTPRedirectHandler, Request


if __package__:
    from . import ack_contract as contract
else:
    import ack_contract as contract


class CredentialError(ValueError):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise CredentialError("站点身份查询禁止重定向")


def credentials_dir(override=None, *, platform=None):
    path = override if override is not None else os.getenv("API_CONTRACT_KIT_CREDENTIALS_DIR")
    if path is None:
        if (platform or os.name) == "nt":
            base = os.getenv("LOCALAPPDATA")
            if not base:
                raise CredentialError("未设置 LOCALAPPDATA")
            path = Path(base) / "api-contract-kit" / "credentials"
        else:
            xdg = Path(os.getenv("XDG_CONFIG_HOME", ""))
            base = xdg if xdg.is_absolute() else Path.home() / ".config"
            path = base / "api-contract-kit" / "credentials"
    root = Path(path)
    if not root.is_absolute() or ".." in root.parts or ".git" in root.parts:
        raise CredentialError("凭据目录须为绝对路径，且不能位于 Git 目录")
    for parent in (root, *root.parents):
        if parent.is_symlink() or (parent / ".git").exists():
            raise CredentialError("拒绝链接或仓库内的凭据目录")
    return root


def _site_path(name, directory):
    if (not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", name) or len(name) > 64 or
            re.fullmatch(r"con|prn|aux|nul|com[0-9]|lpt[0-9]", name)):
        raise CredentialError("站点别名无效")
    return credentials_dir(directory) / name


def _check_private(path, directory=False):
    info = path.lstat()
    required = stat.S_ISDIR if directory else stat.S_ISREG
    if not required(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
        raise CredentialError("拒绝链接或特殊凭据文件")
    if not directory and info.st_nlink != 1:
        raise CredentialError("拒绝硬链接凭据")
    if os.name == "nt":
        _check_windows_acl(path)
    elif info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise CredentialError("凭据目录或文件须仅当前用户可访问")


def _check_windows_acl(path):
    # Use SIDs, including inherited ACEs, rather than parsing localized icacls output.
    system = Path(os.environ["SystemRoot"]) / "System32"
    command = """
$ErrorActionPreference = 'Stop'
$sid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User
$acl = Get-Acl -LiteralPath $env:ACK_ACL_PATH
$type = [System.Security.Principal.SecurityIdentifier]
if ($acl.GetOwner($type).Value -ne $sid.Value -or -not $acl.AreAccessRulesCanonical) { exit 1 }
$rules = $acl.GetAccessRules($true, $true, $type)
if ($rules.Count -eq 0) { exit 1 }
foreach ($rule in $rules) {
    if ($rule.IdentityReference.Value -ne $sid.Value -or $rule.AccessControlType -ne 'Allow') { exit 1 }
}
exit 0
"""
    result = subprocess.run([str(system / "WindowsPowerShell/v1.0/powershell.exe"),
                             "-NoProfile", "-NonInteractive", "-Command", command],
                            env={"SystemRoot": os.environ["SystemRoot"], "ACK_ACL_PATH": str(path)},
                            capture_output=True, timeout=15)
    if result.returncode:
        raise CredentialError("Windows 凭据所有者或 ACL 不符合当前用户独占要求")


def _protect_windows(path, directory):
    # Set a private ACL on a new empty file before writing any token bytes.
    system = Path(os.environ["SystemRoot"]) / "System32"
    user = subprocess.check_output([str(system / "whoami.exe"), "/user", "/fo", "csv", "/nh"])
    sid = next(csv.reader([user.decode("ascii", errors="replace").strip()]))[1]
    if not re.fullmatch(r"S-1-(?:[0-9]+-)*[0-9]+", sid):
        raise CredentialError("无法核对 Windows 用户身份")
    scope = "(OI)(CI)" if directory else ""
    subprocess.run([str(system / "icacls.exe"), str(path), "/inheritance:r",
                    "/grant:r", f"*{sid}:{scope}F"], check=True, capture_output=True)
    _check_windows_acl(path)


def _write(path, data):
    with NamedTemporaryFile(dir=path.parent, delete=False) as file:
        tmp = Path(file.name)
        try:
            if os.name == "nt":
                _protect_windows(tmp, False)
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
            file.close()
            os.replace(tmp, path)
        finally:
            file.close()
            tmp.unlink(missing_ok=True)


@contextmanager
def _locked_root(root, *, create=False):
    if create and not root.exists():
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if os.name == "nt":
            _protect_windows(root, True)
    _check_private(root, directory=True)
    if os.name == "nt":
        import msvcrt
        lock = root / ".credentials.lock"
        if lock.exists():
            _check_private(lock)
        with lock.open("a+b") as handle:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)


def _binding(path):
    _check_private(path, directory=True)
    config_path = path / "site.json"
    _check_private(config_path)
    if config_path.stat().st_size > 4096:
        raise CredentialError("站点配置超限")
    config = contract.decode(config_path.read_bytes())
    if set(config) not in ({"registry", "account"}, {"registry", "account", "siteId"}):
        raise CredentialError("站点配置格式错误")
    _validate_binding(config["registry"], config["account"])
    if "siteId" in config:
        contract.site_id(config["siteId"])
    return config


def _validate_binding(registry, account):
    parts = urlsplit(registry)
    if (parts.scheme != "https" or not parts.hostname or parts.port == 0 or parts.username is not None or
            parts.password is not None or parts.query or parts.fragment or
            not re.fullmatch(r"/(?:[A-Za-z0-9_-]+/)*registry\.json", parts.path) or
            any(c.isspace() for c in registry) or "\\" in registry or
            not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", account)):
        raise CredentialError("站点地址或账号不合法")


def _site_id(registry):
    request = Request(registry, headers={"Cache-Control": "no-store"})
    try:
        with build_opener(NoRedirect).open(request, timeout=15) as response:
            raw = response.read(16 * 1024 * 1024 + 1)
            if response.status != 200 or len(raw) > 16 * 1024 * 1024:
                raise CredentialError("站点清单响应异常")
            doc = contract.decode(raw)
    except HTTPError as exc:
        exc.close()
        raise CredentialError(f"站点清单核验失败 HTTP {exc.code}") from None
    if doc.get("schemaVersion") != 1 or doc.get("name") != contract.NAME or "siteId" not in doc:
        raise CredentialError("站点清单缺少有效身份，请核对服务版本和地址")
    return contract.site_id(doc["siteId"])


def identify(registry, account, token, site_id):
    _validate_binding(registry, account)
    if not re.fullmatch(r"ack_[A-Za-z0-9_-]{64}", token):
        raise CredentialError("账号令牌格式错误")
    url = registry.rsplit("/", 1)[0] + "/api/v1/me"
    request = Request(url, headers={"Authorization": "Bearer " + token, "Cache-Control": "no-store"})
    try:
        with build_opener(NoRedirect).open(request, timeout=15) as response:
            data = response.read(65537)
            if response.status != 200 or len(data) > 65536:
                raise CredentialError("身份响应异常")
            identity = json.loads(data)
    except HTTPError as exc:
        exc.close()
        if exc.code == 404:
            raise CredentialError("站点未提供身份查询，请核对服务版本和反代入口") from None
        raise CredentialError(f"身份核验失败 HTTP {exc.code}") from None
    if not isinstance(identity, dict) or identity.get("siteId") != site_id:
        raise CredentialError("身份接口与站点清单不一致")
    if (identity.get("account") != account or
            "namespace" not in identity or identity["namespace"] is not None):
        raise CredentialError("站点账号与本机配置不符，或令牌仅限单个项目")
    if (type(identity.get("admin")) is not bool or
            any(not isinstance(identity.get(k), list) or
                not all(isinstance(v, str) for v in identity[k])
                for k in ("owned", "maintained", "capabilities"))):
        raise CredentialError("站点身份响应不完整")
    if any(token in value for key in ("owned", "maintained", "capabilities") for value in identity[key]):
        raise CredentialError("站点身份响应包含异常数据")
    return {k: identity[k] for k in ("siteId", "account", "admin", "namespace", "owned",
                                     "maintained", "capabilities")}


def _check_unique(path, registry, site_id, *, pinned):
    for sibling in path.parent.iterdir():
        if sibling == path or not sibling.is_dir() or not (sibling / "site.json").is_file():
            continue
        other = _binding(sibling)
        if other["registry"] == registry or other.get("siteId") == site_id:
            raise CredentialError("此站点已有其他绑定，请核对账号和默认地址")
        if "siteId" in other:
            continue
        # Only an established identity can safely proceed past an unresolved legacy alias.
        try:
            other_id = _site_id(other["registry"])
        except (OSError, ValueError, TypeError, AttributeError, RecursionError):
            if pinned:
                continue
            raise CredentialError("旧站点身份尚未核实，请先确认旧绑定再配置") from None
        if other_id == site_id:
            raise CredentialError("此站点已有其他绑定，请核对账号和默认地址")


def _read_token(path):
    file = path / "account.token"
    _check_private(file)
    if file.stat().st_size > 128:
        raise CredentialError("令牌文件过长")
    return file.read_bytes().decode("ascii").removesuffix("\n").removesuffix("\r")


def _save_binding(path, config):
    _write(path / "site.json", json.dumps(config, ensure_ascii=False).encode("utf8") + b"\n")


def _load(path, new_registry=None):
    config = _binding(path)
    registry = config["registry"]
    if new_registry is not None:
        _validate_binding(new_registry, config["account"])
        registry = new_registry
    expected = config.get("siteId")
    if expected is None and new_registry is not None:
        expected = _site_id(config["registry"])
    observed = _site_id(registry)
    if expected is not None and observed != expected:
        raise CredentialError("站点身份已变化，停止发送令牌")
    _check_unique(path, registry, observed, pinned="siteId" in config)
    token = _read_token(path)
    identity = identify(registry, config["account"], token, observed)
    if new_registry is not None or "siteId" not in config:
        _save_binding(path, {**config, "registry": registry, "siteId": observed})
    return registry, token, identity


def load_site(name, directory=None, *, new_registry=None):
    try:
        path = _site_path(name, directory)
        with _locked_root(path.parent):
            return _load(path, new_registry)
    except CredentialError:
        raise
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError, subprocess.SubprocessError):
        raise CredentialError("无法读取或核验指定站点凭据") from None


def configure(name, registry, account, token, *, directory=None, replace=False):
    """Provision only the selected account. Never switch an existing binding implicitly."""
    try:
        path = _site_path(name, directory)
        _validate_binding(registry, account)
        with _locked_root(path.parent, create=not replace):
            if path.exists():
                previous = _binding(path)
                if not replace or previous["registry"] != registry or previous["account"] != account:
                    raise CredentialError("站点已存在，轮换须确认原账号与地址并使用 --replace")
                _check_private(path / "account.token")
            elif replace:
                raise CredentialError("轮换目标不存在")
            else:
                previous = {}
            site_id = _site_id(registry)
            if previous.get("siteId", site_id) != site_id:
                raise CredentialError("站点身份已变化，停止发送令牌")
            _check_unique(path, registry, site_id, pinned="siteId" in previous)
            identity = identify(registry, account, token, site_id)
            config = {"registry": registry, "account": account, "siteId": site_id}
            data = token.encode("ascii") + b"\n"
            if replace:
                _write(path / "account.token", data)
                if "siteId" not in previous:
                    _save_binding(path, config)
            else:
                with TemporaryDirectory(dir=path.parent, prefix=".configure-") as tmp:
                    stage = Path(tmp) / "binding"
                    stage.mkdir(mode=0o700)
                    if os.name == "nt":
                        _protect_windows(stage, True)
                    _save_binding(stage, config)
                    _write(stage / "account.token", data)
                    if _binding(stage) != config or _read_token(stage) != token:
                        raise CredentialError("凭据写入校验失败")
                    os.replace(stage, path)
            return {"site": name, "siteId": site_id, "account": account, "admin": identity["admin"]}
    except CredentialError:
        raise
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError, subprocess.SubprocessError):
        raise CredentialError("无法保存或验证指定站点凭据") from None
