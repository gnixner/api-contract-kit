"""Backup export and verification for a registry volume.

Export requires the write lock and refuses to run while operations are pending:
a backup is only trustworthy when it contains the newest delete/revoke/reserve
records, so the caller must recover (finish) in-flight work first. The SQLite
file is copied with the SQLite online backup API; copying the raw file alone
is never treated as a backup.

Every export carries a complete digest manifest; verify and restore actually
re-check every byte against it, plus pointer/snapshot/DB internal consistency.
"""
import json
import os
import tempfile
import shutil
import sqlite3
import uuid
from pathlib import Path

from . import db as dbm
from . import statecheck
from .errors import RecoveryFailed, Unavailable, ValidationFailed
from .util import digest, dumps, fsync_dir, persist_json, utcnow
from .volume import Volume, WriteLock

EXPORT_FORMAT = 3
MANIFEST_NAME = "backup.json"
# backup.json itself is excluded from the file digest list; instead its
# format/exportedAt/current fields are covered by the embedded "self" digest,
# so editing the digest list (even consistently) breaks verification.
_EXCLUDED = {MANIFEST_NAME}


def _tree_digests(root):
    values = {}
    for path in sorted(Path(root).rglob("*")):
        if path.is_symlink():
            raise ValidationFailed("备份内禁止符号链接")
        if path.is_file():
            rel = path.relative_to(root).as_posix()
            if rel not in _EXCLUDED:
                values[rel] = digest(path.read_bytes())
    return values


def _read_current_raw(directory):
    raw = (Path(directory) / "current").read_bytes().decode("ascii").strip()
    return raw or None


def export_backup(volume, dest):
    """Copy a consistent, restorable image of the volume into empty directory dest."""
    dest = Path(dest)
    if dest.exists() and any(dest.iterdir()):
        raise Unavailable("导出目标必须为空目录: %s" % dest)
    dest.mkdir(parents=True, exist_ok=True)
    with WriteLock(volume.path):
        marker = volume.format_info()
        if marker["format"] == 1 or "previousSiteId" in marker:
            raise Unavailable("请先用新版服务完成卷升级再导出")
        if volume_pending(volume):
            raise Unavailable("存在未完成操作，先恢复再备份")
        # 统一状态校验入口：损坏的卷不允许导出
        conn = dbm.connect(volume.db_path)
        try:
            dbm.migrate(conn)
            statecheck.verify_committed_state(volume, dbm.Store(conn), disclosure=True)
            conn.commit()
        finally:
            conn.close()
        _online_backup(volume.db_path, dest / "registry.db")
        for name in ("packages", "snapshots"):
            shutil.copytree(volume.path / name, dest / name)
        shutil.copy2(volume.current_path, dest / "current")
        shutil.copy2(volume.path / "VOLUME_FORMAT", dest / "VOLUME_FORMAT")
        current = volume.read_current()
        body = {"format": EXPORT_FORMAT, "exportedAt": utcnow(), "current": current}
        body["self"] = digest(dumps(body))
        body["files"] = _tree_digests(dest)
        persist_json(dest / MANIFEST_NAME, body)
        fsync_dir(dest)
    return {"format": EXPORT_FORMAT, "exportedAt": body["exportedAt"], "current": current,
            "manifestSha256": digest((dest / MANIFEST_NAME).read_bytes())}


def _online_backup(src, dest):
    source = sqlite3.connect(str(src))
    try:
        target = sqlite3.connect(str(dest))
        try:
            source.backup(target)
        finally:
            target.close()
    finally:
        source.close()


def volume_pending(volume):
    from . import db as dbm
    conn = dbm.connect(volume.db_path)
    try:
        dbm.migrate(conn)
        return [r["id"] for r in conn.execute(
            "SELECT id FROM operations WHERE status='pending'").fetchall()]
    finally:
        conn.close()


def verify_export(directory, expected_sha256=None):
    """Check a backup image: self digest, per-file digests, then the unified
    committed-state verification (pointer, snapshot internals, package bytes,
    DB <-> registry deep consistency)."""
    directory = Path(directory)
    info = directory / MANIFEST_NAME
    if not info.is_file():
        raise ValidationFailed("缺少 %s，不是服务备份" % MANIFEST_NAME)
    raw = info.read_bytes()
    if expected_sha256 is not None and digest(raw) != expected_sha256:
        raise ValidationFailed("导出清单与独立可信摘要不符")
    meta = json.loads(raw.decode("utf-8"))
    if meta.get("format") != EXPORT_FORMAT:
        raise ValidationFailed("备份格式版本不兼容")
    expected = meta.get("files")
    if not isinstance(expected, dict) or not expected:
        raise ValidationFailed("备份缺少文件摘要清单")

    for name in ("registry.db", "current", "VOLUME_FORMAT", "packages", "snapshots"):
        if not (directory / name).exists():
            raise ValidationFailed("备份缺少: " + name)

    # Check metadata and file inventory separately.
    signed = {k: v for k, v in meta.items() if k not in ("self", "files")}
    if meta.get("self") != digest(dumps(signed)):
        raise ValidationFailed("备份清单自身摘要不符")

    # 1. every byte matches the export-time digest; nothing missing or extra
    actual = _tree_digests(directory)
    if actual != expected:
        changed = sorted(set(actual) ^ set(expected) |
                         {k for k in set(actual) & set(expected)
                          if actual[k] != expected[k]})
        raise ValidationFailed("备份内容摘要不符: %s" % ", ".join(changed[:5]))

    # 2. unified committed-state verification on the backup image itself
    vol = Volume(directory)
    if "previousSiteId" in vol.format_info():
        raise ValidationFailed("备份包含未完成的卷升级")
    conn = sqlite3.connect((directory / "registry.db").resolve().as_uri() + "?mode=ro&immutable=1", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        if conn.execute("PRAGMA quick_check").fetchone()[0] != "ok" or conn.execute("PRAGMA foreign_key_check").fetchone():
            raise ValidationFailed("数据库完整性检查失败")
        if conn.execute("SELECT 1 FROM operations WHERE status='pending'").fetchone():
            raise ValidationFailed("备份存在待完成操作")
        statecheck.verify_committed_state(vol, dbm.Store(conn), disclosure=True, backfill=False)
    finally:
        conn.close()

    current = _read_current_raw(directory)
    if current != meta["current"]:
        raise ValidationFailed("备份代次不符")
    return {"format": meta["format"], "current": current,
            "packages": len([k for k in actual if k.endswith(".zip")]),
            "files": len(actual), "exportedAt": meta["exportedAt"]}


def restore_backup(source, volume, expected_sha256=None, *, fork_admin=None):
    """Publish the restored directory atomically, already paused for cutover."""
    from .engine import Engine, new_token

    if fork_admin is not None and not expected_sha256:
        raise ValidationFailed("独立恢复须核对可信备份清单摘要")
    source = Path(source)
    verify_export(source, expected_sha256)
    volume = Path(volume)
    if volume.is_symlink() or (volume.exists() and (not volume.is_dir() or any(volume.iterdir()))):
        raise Unavailable("恢复目标必须为空目录，不能覆盖运行中的卷")
    volume.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=volume.parent, prefix=".restore-") as tmp:
        target = Path(tmp) / "volume"
        target.mkdir(mode=0o700)
        for name in ("packages", "snapshots"):
            shutil.copytree(source / name, target / name)
        for name in ("registry.db", "current", "VOLUME_FORMAT"):
            shutil.copy2(source / name, target / name)
        # Verify the copy before changing local maintenance state.
        shutil.copy2(source / MANIFEST_NAME, target / MANIFEST_NAME)
        verify_export(target, expected_sha256)
        (target / MANIFEST_NAME).unlink()
        (target / "tmp").mkdir()
        restored = Volume(target)
        if fork_admin is not None:
            restored.begin_upgrade(fork=True)
        conn = dbm.connect(target / "registry.db")
        try:
            store = dbm.Store(conn)
            paused = bool(conn.execute("SELECT 1 FROM accounts LIMIT 1").fetchone())
            if paused:
                store.set_site_state("writes_paused", True)
            if fork_admin is not None:
                admin = store.get_account(fork_admin)
                if not admin or not admin["is_admin"] or admin["status"] != "active":
                    raise ValidationFailed("独立恢复须指定有效管理员账号")
                conn.execute("UPDATE tokens SET revoked_at=?, revoked_reason='site fork' WHERE revoked_at IS NULL",
                             (utcnow(),))
                plain = new_token()
                token_id = uuid.uuid4().hex
                store.add_token(token_id, fork_admin, None, digest(plain.encode()), "site fork")
                store.audit(fork_admin, token_id, None, "site.fork", {"siteId": restored.format_info()["siteId"]})
            conn.commit()
        finally:
            conn.close()
        Engine(target).open()
        result = {"restored": str(volume), "current": restored.read_current(), "writesPaused": paused,
                  "siteId": restored.format_info()["siteId"]}
        if fork_admin is not None:
            result["token"] = plain
        fsync_dir(target)
        os.replace(target, volume)
        fsync_dir(volume.parent)
    return result


def export_manifest_bytes(directory):
    """Integrity manifest (path -> sha256) covering every file of a backup image."""
    values = _tree_digests(directory)
    if not values:
        raise RecoveryFailed("备份目录为空")
    return dumps({"format": EXPORT_FORMAT, "files": values})
