"""Unified committed-state verification -- the single state-check entry.

Used by engine startup (refuse readiness), every locked write (refuse writes on
corruption), backup export (refuse exporting a broken volume) and backup
verification (refuse restoring one). Checks, in order:

1. pointer format and snapshot directory (volume.validate_current)
2. registry bytes vs manifest registrySha256
3. registry URLs vs manifest package map (set equality)
4. every mapped package exists in the private store with matching digest
5. committed_generation cross-check: the pointer must equal the generation
   recorded at materialization time (backfilled for legacy volumes)
6. deep DB <-> registry consistency: core versions (with digests), per-profile
   version maps (with digests), deprecated flags, latest == max(versions)
"""
import json
from zipfile import BadZipFile

from . import ack_contract as contract
from .errors import RecoveryFailed
from .util import check_version, digest

COMMITTED_KEY = "committed_generation"


def _registry_urls(registry):
    groups = [registry["core"], *registry.get("profiles", {}).values(),
              *registry.get("archivedProfiles", {}).values()]
    return {entry["url"]: entry["sha256"]
            for group in groups for entry in group.get("versions", {}).values()}


def verify_snapshot_files(volume, current, disclosure=False):
    """Filesystem-level consistency of one snapshot generation."""
    snap = volume.snapshot_dir(current)
    try:
        registry_bytes = (snap / "registry.json").read_bytes()
        manifest = json.loads((snap / "manifest.json").read_bytes().decode("utf-8"))
    except (OSError, ValueError) as exc:
        raise RecoveryFailed("代次 %s 快照不可读: %s" % (current, exc))
    if not isinstance(manifest, dict) or manifest.get("generation") != current:
        raise RecoveryFailed("代次清单与目录名不一致: %s" % current)
    if digest(registry_bytes) != manifest.get("registrySha256"):
        raise RecoveryFailed("代次 %s registry 摘要与清单不符" % current)
    for name, field in (("catalog.json", "catalogSha256"), ("SHA256SUMS", "sumsSha256")):
        if field in manifest:
            file = snap / name
            if not file.is_file() or digest(file.read_bytes()) != manifest[field]:
                raise RecoveryFailed("快照文件摘要不符: " + name)
    packages = manifest.get("packages")
    if not isinstance(packages, dict):
        raise RecoveryFailed("代次 %s 缺少包映射" % current)
    try:
        registry = json.loads(registry_bytes.decode("utf-8"))
    except ValueError as exc:
        raise RecoveryFailed("代次 %s registry 非法: %s" % (current, exc))
    if _registry_urls(registry) != packages:
        raise RecoveryFailed("代次 %s 包映射与 registry 不一致" % current)
    for rel, sha in packages.items():
        if rel.startswith("/") or ".." in rel.split("/") or "\\" in rel:
            raise RecoveryFailed("包路径非法")
        target = volume.packages / rel
        if not target.is_file():
            raise RecoveryFailed("私有包缺失: %s" % rel)
        data = target.read_bytes()
        if digest(data) != sha:
            raise RecoveryFailed("私有包摘要不符: %s" % rel)
        if disclosure and rel.startswith("profiles/"):
            try:
                contract.check_disclosure(contract.unpack(data), historical=True)
            except (ValueError, OSError, TypeError, KeyError, RecursionError, BadZipFile) as exc:
                raise RecoveryFailed("Profile 公开检查失败: " + rel) from exc
    if disclosure:
        try:
            contract.check_registry_metadata(registry)
            catalog = json.loads((snap / "catalog.json").read_bytes())
            for item in catalog["profiles"]:
                contract.check_package_group({k: value for k, value in item.items() if k != "docs"})
                for text in item["docs"].values():
                    contract.check_text(text, "catalog", historical=True)
        except (ValueError, TypeError, KeyError, RecursionError) as exc:
            raise RecoveryFailed("公开元数据校验失败") from exc
    return registry


def _logical_db_registry(conn, registry, blocked):
    db_core = {r[0]: r[1] for r in conn.execute(
        "SELECT version, sha256 FROM core_versions").fetchall()}
    reg_core = {v: e["sha256"]
                for v, e in registry.get("core", {}).get("versions", {}).items()}
    if reg_core and registry["core"]["latest"] != max(reg_core, key=check_version):
        raise RecoveryFailed("核心最新版本不符")
    if db_core != reg_core:
        raise RecoveryFailed("数据库与快照核心版本不一致")
    reg_profiles = registry.get("profiles", {})
    db_profiles = {r[0]: r[1] for r in conn.execute(
        "SELECT id, status FROM namespaces WHERE status != 'deleted'").fetchall()}
    visible = {row[0] for row in conn.execute("SELECT namespace,version,filename FROM versions")
               if f"profiles/{row[0]}/{row[1]}/{row[2]}" not in blocked}
    db_profiles = {pid: status for pid, status in db_profiles.items() if pid in visible}
    if set(db_profiles) != set(reg_profiles):
        raise RecoveryFailed("数据库与快照的配置清单不一致")
    for ns_id, status in db_profiles.items():
        group = reg_profiles[ns_id]
        if (status == "deprecated") != (group.get("status") == "deprecated"):
            raise RecoveryFailed("配置 %s 生命周期状态不一致" % ns_id)
        db_versions = {r[0]: r[1] for r in conn.execute(
            "SELECT version, sha256, filename FROM versions WHERE namespace=?", (ns_id,)).fetchall()
                       if f"profiles/{ns_id}/{r[0]}/{r[2]}" not in blocked}
        reg_versions = {v: e["sha256"] for v, e in group["versions"].items()}
        if db_versions != reg_versions:
            raise RecoveryFailed("配置 %s 版本记录不一致" % ns_id)
        if group["latest"] != max(reg_versions, key=check_version):
            raise RecoveryFailed("配置 %s latest 不一致" % ns_id)


def verify_committed_state(volume, store, disclosure=False, *, backfill=True):
    """Full check. Raises RecoveryFailed; returns the current generation or None.

    Legacy volumes without a committed_generation record are backfilled once the
    rest of the state verifies, so the cross-check protects every new volume."""
    current = volume.validate_current()
    schema = store.conn.execute("SELECT max(version) FROM schema_migrations").fetchone()[0]
    if schema and schema >= 4:
        invalid = store.conn.execute(
            "SELECT 1 FROM profile_access p JOIN namespaces n ON p.namespace=n.id "
            "WHERE p.account_id=n.owner_account_id OR p.granted_by<>n.owner_account_id "
            "OR (n.status='deleted' AND p.revoked_at IS NULL) "
            "OR EXISTS (SELECT 1 FROM tokens t WHERE t.namespace=p.namespace "
            "AND t.account_id=p.account_id AND t.revoked_at IS NULL) LIMIT 1").fetchone()
        if invalid:
            raise RecoveryFailed("项目授权与所有权或旧令牌冲突")
    blocked = store.get_site_state("withdrawn") or {}
    if current:
        manifest = volume.read_manifest(current)
        deleted = {f"profiles/{r[0]}/{r[1]}/{r[2]}" for r in store.conn.execute(
            "SELECT namespace, version, filename FROM versions JOIN namespaces "
            "ON namespace=id WHERE status='deleted'")}
        deleted.update(blocked)
        if blocked and "deleted" not in manifest:
            raise RecoveryFailed("缺少撤回记录")
        if "deleted" in manifest and set(manifest["deleted"]) != deleted:
            raise RecoveryFailed("删除记录与快照不符")
        if deleted.intersection(manifest["packages"]):
            raise RecoveryFailed("已删除包仍可下载")
        if blocked:
            catalog = json.loads((volume.snapshot_dir(current) / "catalog.json").read_bytes())
            if sorted(blocked) != catalog.get("withdrawn"):
                raise RecoveryFailed("目录撤回记录不一致")
            for url, sha in blocked.items():
                if not url.startswith("profiles/") or ".." in url.split("/"):
                    raise RecoveryFailed("撤回路径非法")
                path = volume.packages / url
                if not path.is_file() or digest(path.read_bytes()) != sha:
                    raise RecoveryFailed("撤回包与留存摘要不符")
    committed = store.get_site_state(COMMITTED_KEY)
    if current is None:
        if committed is not None or store.list_core_versions() or store.list_namespaces():
            raise RecoveryFailed(
                "current 指针缺失但数据库记录已提交代次 %s" % committed)
        return None
    if committed is not None and committed != current:
        raise RecoveryFailed(
            "current 指针 %s 与已提交代次 %s 不符" % (current, committed))
    registry = verify_snapshot_files(volume, current, disclosure)
    marker = volume.format_info()
    identity = registry.get("siteId")
    if identity != marker.get("siteId") and ("previousSiteId" not in marker or
                                             identity != marker["previousSiteId"]):
        raise RecoveryFailed("卷与公开清单的站点身份不一致")
    if identity is not None:
        catalog = json.loads((volume.snapshot_dir(current) / "catalog.json").read_bytes())
        if catalog.get("siteId") != identity:
            raise RecoveryFailed("目录与公开清单的站点身份不一致")
        if sorted(catalog["deleted"]) != sorted(n["id"] for n in store.list_namespaces()
                                                 if n["status"] == "deleted"):
            raise RecoveryFailed("目录与数据库的删除记录不一致")
    _logical_db_registry(store.conn, registry, blocked)
    if (store.get_site_state("archived_profiles") or {}) != registry.get("archivedProfiles", {}):
        raise RecoveryFailed("归档版本与快照不一致")
    if committed is None and backfill:
        store.set_site_state(COMMITTED_KEY, current)
        store.conn.commit()
    return current
