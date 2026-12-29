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
import shutil
import sqlite3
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
    return {"format": EXPORT_FORMAT, "exportedAt": body["exportedAt"], "current": current}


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


def verify_export(directory):
    """Check a backup image: self digest, per-file digests, then the unified
    committed-state verification (pointer, snapshot internals, package bytes,
    DB <-> registry deep consistency)."""
    directory = Path(directory)
    info = directory / MANIFEST_NAME
    if not info.is_file():
        raise ValidationFailed("缺少 %s，不是服务备份" % MANIFEST_NAME)
    meta = json.loads(info.read_text(encoding="utf-8"))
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
    conn = sqlite3.connect((directory / "registry.db").resolve().as_uri() + "?mode=ro&immutable=1", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        if conn.execute("PRAGMA quick_check").fetchone()[0] != "ok" or conn.execute("PRAGMA foreign_key_check").fetchone():
            raise ValidationFailed("数据库完整性检查失败")
        if conn.execute("SELECT 1 FROM operations WHERE status='pending'").fetchone():
            raise ValidationFailed("备份存在待完成操作")
        statecheck.verify_committed_state(vol, dbm.Store(conn), disclosure=True)
    finally:
        conn.close()

    current = _read_current_raw(directory)
    if current != meta["current"]:
        raise ValidationFailed("备份代次不符")
    return {"format": meta["format"], "current": current,
            "packages": len([k for k in actual if k.endswith(".zip")]),
            "files": len(actual), "exportedAt": meta["exportedAt"]}


def restore_backup(source, volume):
    """Rebuild an empty volume from a verified backup image (offline restore)."""
    source = Path(source)
    verify_export(source)
    volume = Path(volume)
    if volume.exists() and any(volume.iterdir()):
        raise Unavailable("恢复目标必须为空目录，不能覆盖运行中的卷")
    volume.mkdir(parents=True)
    shutil.copytree(source / "packages", volume / "packages")
    shutil.copytree(source / "snapshots", volume / "snapshots")
    shutil.copy2(source / "registry.db", volume / "registry.db")
    shutil.copy2(source / "current", volume / "current")
    shutil.copy2(source / "VOLUME_FORMAT", volume / "VOLUME_FORMAT")
    (volume / "tmp").mkdir(exist_ok=True)
    fsync_dir(volume)
    return {"restored": str(volume), "current": _read_current_raw(source)}


def export_manifest_bytes(directory):
    """Integrity manifest (path -> sha256) covering every file of a backup image."""
    values = _tree_digests(directory)
    if not values:
        raise RecoveryFailed("备份目录为空")
    return dumps({"format": EXPORT_FORMAT, "files": values})
