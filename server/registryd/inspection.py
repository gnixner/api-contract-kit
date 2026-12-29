"""Inspect an offline or live volume without opening Engine or writing SQLite sidecars."""
from contextlib import closing, nullcontext
from pathlib import Path
import shutil
import sqlite3
from tempfile import TemporaryDirectory

from . import ack_contract as contract
from . import db, statecheck
from .errors import RecoveryFailed, ValidationFailed
from .util import digest, dumps
from .volume import Volume, WriteLock


def _fingerprint(conn, queries):
    # The report contains no token material, identifiers or private metadata.
    rows = [[tuple(row) for row in conn.execute(query)] for query in queries]
    return digest(dumps(rows))


def _next_step(store, report, owners, core):
    if report["pendingOperations"] or report["upgradePending"]:
        return "recover"
    if report["volumeFormat"] == 1 or report["schema"] < db.SCHEMA_VERSION:
        return "upgrade"
    if not report["activeAdmins"]:
        return "check-admin"
    if owners is not None:
        if not isinstance(owners, dict) or not all(isinstance(v, str) for v in owners.values()):
            raise ValidationFailed("所有者映射无效")
        missing = 0
        for pid, owner in owners.items():
            contract.ident(pid)
            account = store.get_account(owner)
            namespace = store.get_namespace(pid)
            if namespace and namespace["owner_account_id"] != owner:
                raise RecoveryFailed("现有归属与预期不符")
            if not account:
                missing += 1
            elif account["status"] != "active":
                raise RecoveryFailed("预期作者不可用")
        report["missingAuthors"] = missing
        if not report["current"]:
            return "invite" if missing else "import-site"
        if missing or not all(store.get_namespace(pid) for pid in owners):
            raise RecoveryFailed("非空卷缺少预期作者或配置，禁止重复导入")
    if core is not None:
        version, _ = contract.unpack_core(core)
        row = store.get_core_version(version)
        if row and row["sha256"] != digest(core):
            raise RecoveryFailed("同版本核心摘要不符")
        if not row:
            return "core-upgrade"
    if not report["coreVersions"]:
        return "core-upgrade"
    return "verify" if report["writesPaused"] else "ready"


def _report(volume, conn, owners, core):
    schema = conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0]
    if schema not in (3, db.SCHEMA_VERSION):
        raise RecoveryFailed("数据库版本不匹配，请用对应版本检查")
    if conn.execute("PRAGMA quick_check").fetchone()[0] != "ok" or conn.execute("PRAGMA foreign_key_check").fetchone():
        raise RecoveryFailed("数据库完整性检查失败")
    store = db.Store(conn)
    pending = store.list_pending_operations()
    current = volume.validate_current()
    if not pending:
        statecheck.verify_committed_state(volume, store, disclosure=True, backfill=False)
    accounts = conn.execute("SELECT id,is_admin,status FROM accounts").fetchall()
    tokens = store.list_tokens()
    active = {t["account_id"] for t in tokens if t["revoked_at"] is None and t["namespace"] is None}
    namespaces = store.list_namespaces()
    grants = conn.execute("SELECT count(*) FROM profile_access").fetchone()[0] if schema >= 4 else 0
    # A v3 volume and its unchanged v4 upgrade must have identical permission digests.
    access = ["SELECT * FROM profile_access ORDER BY namespace,account_id"] if grants else []
    marker = volume.format_info()
    report = {
        "format": 1, "volumeFormat": marker["format"], "upgradePending": "previousSiteId" in marker,
        "siteId": marker.get("siteId"), "schema": schema, "current": current, "pendingOperations": len(pending),
        "writesPaused": bool(store.get_site_state("writes_paused", False)),
        "coreVersions": [r["version"] for r in store.list_core_versions()],
        "publicPackages": len(volume.read_manifest(current)["packages"]) if current else 0,
        "profiles": len(namespaces), "deleted": sum(r["status"] == "deleted" for r in namespaces),
        "accounts": len(accounts), "frozen": sum(r["status"] == "frozen" for r in accounts),
        "activeAdmins": sum(r["id"] in active and r["is_admin"] and r["status"] == "active" for r in accounts),
        "revokedTokens": sum(t["revoked_at"] is not None for t in tokens),
        "activeGrants": sum(len(store.list_access(n["id"])) for n in namespaces) if access else 0,
        "reservedIds": conn.execute("SELECT count(*) FROM reserved_ids").fetchone()[0],
        "withdrawn": len(store.get_site_state("withdrawn", {})),
        "permissionsSha256": _fingerprint(conn, [
            "SELECT id,label,is_admin,status FROM accounts ORDER BY id",
            "SELECT id,account_id,namespace,token_hash,revoked_at,revoked_reason FROM tokens ORDER BY id",
            "SELECT id,owner_account_id,status FROM namespaces ORDER BY id", *access]),
        "historySha256": _fingerprint(conn, [
            "SELECT * FROM reserved_ids ORDER BY id", "SELECT * FROM versions ORDER BY namespace,version",
            "SELECT * FROM core_versions ORDER BY version",
            "SELECT key,value FROM site_state WHERE key != 'writes_paused' ORDER BY key"]),
    }
    report["next"] = _next_step(store, report, owners, core)
    return report


def inspect_volume(path, *, owners=None, core=None):
    volume = Volume(path)
    if not volume.path.is_dir():
        raise RecoveryFailed("检查目录不存在")
    if not any(volume.path.iterdir()):
        return {"initialized": False, "next": "init"}
    volume.require_initialized()
    lock = volume.path / ".lock"
    # A freshly restored, unopened volume has no lock. It must be offline.
    guard = WriteLock(volume.path, readonly=True) if lock.exists() else nullcontext()
    with guard, TemporaryDirectory() as tmp:
        # SQLite may create or update a WAL shared-memory file even on a read-only
        # connection. Read a private, short-lived copy while the writer is excluded.
        copy = Path(tmp) / "registry.db"
        shutil.copyfile(volume.db_path, copy)
        wal = volume.path / "registry.db-wal"
        if wal.exists():
            shutil.copyfile(wal, copy.with_suffix(".db-wal"))
        with closing(sqlite3.connect(copy.as_uri() + "?mode=ro", uri=True)) as conn:
            conn.row_factory = sqlite3.Row
            return _report(volume, conn, owners, core)
