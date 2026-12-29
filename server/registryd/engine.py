"""The serial publish engine: every public mutation runs the same commit protocol.

Contract: docs/server/operations.md. Ordering:

1. stage candidate: validate the upload and build the would-be state
2. take the cross-process write lock; recover any unfinished commit; RE-AUTHENTICATE
   the actor against the latest token/account state; re-check the idempotency key,
   ownership, lifecycle and versions
3. persist immutable package bytes (fsync), build the next snapshot from committed
   state plus the candidate's pure delta, self-verify on re-read
4. one SQLite transaction records the pending operation: target generation,
   the materialization payload, the pre-generated response and the audit intent.
   NO business state changes before the switch.
5. atomic current-pointer switch -- the only point the outside world changes
6. one SQLite transaction materializes the business state (idempotently, also
   used by recovery), finalizes the operation and writes the final audit;
   only now may callers see success. Failure here leaves the operation pending
   and refuses further writes until recovery completes it.

Every operation uses its own short-lived SQLite connection: writes are
serialized by the file lock, and no transaction can ever span threads.

Startup recovery rule (chosen per the MVP plan): pointer switched -> materialize
and finalize the commit; pointer not switched -> abort the candidate (nothing
was ever materialized, so aborting is a pure status change). Recovery failure
refuses readiness and never moves the pointer backwards on its own.
"""
import json
import secrets
import uuid
from contextlib import contextmanager
from zipfile import BadZipFile

from . import db as dbm
from . import ack_contract as contract
from .errors import (Conflict, EngineError, Forbidden, Gone, IdempotencyConflict,
                     NotFound, PayloadTooLarge, RecoveryFailed, StateConflict,
                     Unauthorized, Unavailable, ValidationFailed)
from . import statecheck
from .util import check_version, digest, dumps, utcnow
from .volume import Volume, WriteLock

TOKEN_PREFIX = "ack_"
TOKEN_BYTES = 48
BASE_FILES = contract.SOURCE_FILES


class Actor:
    """An authenticated principal. Collaborator tokens carry a namespace scope."""

    def __init__(self, account_id, token_id, namespace=None, is_admin=False):
        self.account_id = account_id
        self.token_id = token_id
        self.namespace = namespace
        self.is_admin = is_admin

    @property
    def is_owner_token(self):
        return self.namespace is None

    def can_write(self, store, ns):
        if self.namespace is not None:
            return self.namespace == ns["id"]
        if self.can_administer(ns):
            return True
        grant = store.profile_access(ns["id"], self.account_id)
        return grant is not None and grant["revoked_at"] is None

    def can_administer(self, ns):
        return self.is_owner_token and ns["owner_account_id"] == self.account_id


def new_token():
    return TOKEN_PREFIX + secrets.token_urlsafe(TOKEN_BYTES)


def _map_validation_error(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except EngineError:
        raise
    except contract.DisclosureError as exc:
        raise ValidationFailed(str(exc), "privacy_violation") from exc
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ValidationFailed("无效文本或 JSON") from exc
    except (ValueError, KeyError, TypeError) as exc:
        raise ValidationFailed(str(exc))


def _materialize_action(store, action, payload, account_id):
    """Idempotently apply the business effect of an operation. Shared by the
    normal commit (step 6) and recovery, so both paths can never diverge."""
    if action in ("publish", "publish_version"):
        if store.get_namespace(payload["id"]) is None:
            store.create_namespace(payload["id"], payload.get("owner") or account_id,
                                   payload["display_name"])
        if store.get_version(payload["id"], payload["version"]) is None:
            store.add_version(payload["id"], payload["version"], payload["filename"],
                              payload["compatible_core"], payload["changes"],
                              payload["size"], payload["sha256"])
        store.add_reserved_id(payload["id"], "published")
    elif action == "import_site":
        registry = payload["registry"]
        owners = payload["owners"]
        sizes = payload["sizes"]
        for version, entry in registry["core"]["versions"].items():
            path = entry["url"]
            store.add_core_version(version, path.split("/")[-1], sizes[path], entry["sha256"])
        for pid, group in registry["profiles"].items():
            name = group["versions"][group["latest"]]["name"]
            store.create_namespace(pid, owners[pid], name)
            store.add_reserved_id(pid, "imported")
            for version, entry in group["versions"].items():
                path = entry["url"]
                store.add_version(pid, version, path.split("/")[-1], entry["compatibleCore"],
                                  entry.get("changes", []), sizes[path], entry["sha256"])
        for key, field in (("archived_profiles", "archivedProfiles"), ("replacements", "replacements")):
            values = registry.get(field, {})
            store.set_site_state(key, values)
            for pid in values:
                store.add_reserved_id(pid, "historical")
    elif action in ("deprecate", "activate", "takedown"):
        store.set_namespace_status(payload["id"], payload["status"])
    elif action in ("delete", "takedown_hard"):
        if store.get_namespace(payload["id"]) is not None and \
                store.get_namespace(payload["id"])["status"] != "deleted":
            store.set_namespace_status(payload["id"], "deleted")
        store.revoke_tokens_for(namespace=payload["id"], reason="profile deleted")
        store.conn.execute("DELETE FROM profile_access WHERE namespace=?", (payload["id"],))
        replacements = store.get_site_state("replacements") or {}
        retired = store.get_site_state("replacements_retired") or {}
        changed = False
        for old in [k for k, m in replacements.items() if m["replacement"] == payload["id"]]:
            retired[old] = replacements.pop(old)
            changed = True
        if changed:
            store.set_site_state("replacements_retired", retired)
            store.set_site_state("replacements", replacements)
        store.add_reserved_id(payload["id"], "deleted")
    elif action == "withdraw_version":
        blocked = store.get_site_state("withdrawn") or {}
        blocked[payload["url"]] = payload["sha256"]
        store.set_site_state("withdrawn", blocked)
        archived = store.get_site_state("archived_profiles") or {}
        if payload["id"] in archived:
            remove_version(archived, payload["id"], payload["version"])
            store.set_site_state("archived_profiles", archived)
    elif action == "update_metadata":
        store.set_namespace_metadata(payload["id"], payload["display_name"],
                                     payload["description"], payload["tags"], payload.get("maintainers", []))
    elif action == "site_upgrade":
        # Only the public identity changes. The volume marker is already durable.
        return
    elif action == "core_upgrade":
        if store.get_core_version(payload["version"]) is None:
            store.add_core_version(payload["version"], payload["filename"],
                                   payload["size"], payload["sha256"])
    else:
        raise RecoveryFailed("未知操作类型，无法物化: " + action)


def remove_version(groups, pid, version):
    group = groups[pid]
    entry = group["versions"].pop(version)
    if group["versions"]:
        group["latest"] = max(group["versions"], key=check_version)
    else:
        del groups[pid]
    return entry


class Candidate:
    """One publishable change. apply() is a pure delta over public state; intent()
    is everything recovery needs to materialize the same change after a crash."""

    action = ""
    result = {}
    audit_detail = {}

    def apply(self, registry, packages):
        raise NotImplementedError

    def intent(self):
        raise NotImplementedError

    def mutate_db(self, store, actor_account):
        _materialize_action(store, self.action, self.intent(), actor_account)

    def writes(self):
        """[(category, *parts, filename, data)] for the private package store."""
        return ()


class SiteUpgrade(Candidate):
    action = "site_upgrade"

    def apply(self, registry, packages):
        # The normal snapshot builder includes the new volume identity.
        pass

    def intent(self):
        return {}


class Engine:
    def __init__(self, volume_path):
        self.volume = Volume(volume_path)
        self.hooks = {}

    # -- lifecycle --------------------------------------------------------------
    def open(self):
        self.volume.require_initialized()
        self.recover()
        return self

    def close(self):
        """Connections are per operation; nothing to hold open."""
        return None

    def __enter__(self):
        return self.open()

    def __exit__(self, *exc):
        self.close()

    @contextmanager
    def session(self):
        """One short-lived SQLite connection. Safe to nest; never shared across threads."""
        conn = dbm.connect(self.volume.db_path)
        try:
            yield conn, dbm.Store(conn)
        finally:
            conn.close()

    def _hook(self, name):
        fn = self.hooks.get(name)
        if fn is not None:
            fn(name)

    # -- recovery ------------------------------------------------------------
    def recover(self):
        """Public recovery: takes the lock itself (startup and CLI use)."""
        with WriteLock(self.volume.path):
            marker = self.volume.begin_upgrade()
            with self.session() as (conn, _):
                dbm.migrate(conn)
            self._recover_locked()
            with self.session() as (conn, store):
                current = statecheck.verify_committed_state(self.volume, store, disclosure=True)
                conn.commit()
            if "previousSiteId" in marker:
                if current and self.volume.read_registry(current).get("siteId") != marker["siteId"]:
                    self._commit_locked(Actor("@migration", None), "site_upgrade", "", None, None,
                                        lambda store: SiteUpgrade())
                self.volume.finish_upgrade(marker)
                with self.session() as (_, store):
                    statecheck.verify_committed_state(self.volume, store)

    def _recover_locked(self):
        """Settle pending operations. Caller must hold the write lock.

        Pointer switched -> materialize (idempotent) + finalize with the stored
        response. Pointer not switched -> abort: nothing was materialized, so no
        undo is ever required. Pointer contradiction -> refuse (RecoveryFailed).
        """
        current = self.volume.validate_current()
        with self.session() as (conn, store):
            pending = store.list_pending_operations()
            for op in pending:
                target = op["target_generation"]
                if current == target:
                    try:
                        _materialize_action(store, op["action"],
                                            json.loads(op["payload"] or "{}"),
                                            op["account_id"])
                    except (KeyError, TypeError) as exc:
                        raise RecoveryFailed(
                            "操作载荷缺失或损坏: %s %s" % (op["id"], exc))
                    store.set_site_state(statecheck.COMMITTED_KEY, target)
                    store.finish_operation(op["id"], "done",
                                           response=json.loads(op["response"] or "null"))
                    store.audit(op["account_id"], None, op["target"],
                                op["action"] + ".recovered", {"generation": target})
                elif current is not None and int(current) > int(target):
                    # writes are serial: a pending op can never lag the pointer
                    raise RecoveryFailed(
                        "代次与操作记录矛盾: current=%s op=%s" % (current, op["id"]))
                else:
                    # 指针未切换（含首次发布未切换）：候选终止，无业务状态可撤
                    store.finish_operation(op["id"], "aborted",
                                           error="crashed before switch")
                    store.audit(op["account_id"], None, op["target"],
                                op["action"] + ".aborted", {"generation": target})
            conn.commit()
        self.volume.reclaim_staging()

    def _reauthenticate(self, actor):
        """Re-validate the actor inside the write lock: revocation and freezing
        ordered before any in-flight write that has not yet reached this point."""
        with self.session() as (_, store):
            row = store.get_token(actor.token_id)
            if row is None:
                raise Unauthorized("令牌无效")
            if row["revoked_at"] is not None:
                if row["revoked_reason"] == "account frozen":
                    raise Forbidden("账号已冻结")
                raise Unauthorized("令牌已撤销")
            if row["account_id"] != actor.account_id or row["namespace"] != actor.namespace:
                raise Forbidden("令牌范围已变化")
            account = store.get_account(actor.account_id)
            if account is None or account["status"] != "active":
                raise Forbidden("账号不可用")
            if actor.is_admin != (bool(account["is_admin"]) and row["namespace"] is None):
                raise Forbidden("管理员权限已变化")

    # -- authentication -------------------------------------------------------
    def authenticate(self, token_value):
        if not isinstance(token_value, str) or not token_value.startswith(TOKEN_PREFIX):
            raise Unauthorized("令牌格式不正确")
        # Serialize usage timestamps with export and read-only inspection.
        with WriteLock(self.volume.path), self.session() as (conn, store):
            row = store.find_token(digest(token_value.encode("utf-8")))
            if row is None:
                raise Unauthorized("令牌无效")
            if row["revoked_at"] is not None:
                if row["revoked_reason"] == "account frozen":
                    raise Forbidden("账号已冻结")
                raise Unauthorized("令牌已撤销")
            account = store.get_account(row["account_id"])
            if account is None:
                raise Unauthorized("令牌归属账号不存在")
            if account["status"] != "active":
                raise Forbidden("账号已冻结")
            if not store.get_site_state("writes_paused", False):
                store.touch_token(row["id"])
                conn.commit()
            return Actor(account["id"], row["id"], namespace=row["namespace"],
                         is_admin=bool(account["is_admin"]) and row["namespace"] is None)

    def require_admin(self, actor):
        if not actor.is_admin:
            raise Forbidden("仅管理员可执行该操作")

    # -- unified write entries ----------------------------------------------------
    def _write_op(self, actor, idem_key, request_hash):
        if idem_key is None:
            return None
        return self._locked_write(actor, lambda store: self._replay(
            store, actor, idem_key, request_hash))

    def _check_operation_access(self, store, actor, operation):
        action, target = operation["action"], operation["target"]
        if actor.namespace and (target != actor.namespace or action not in ("publish_version", "update_metadata")):
            raise Forbidden("令牌范围不匹配")
        if action in ("issue", "revoke") and not actor.is_admin:
            if not actor.can_administer(self._require_namespace(store, target)):
                raise Forbidden("仅所有者可查询该令牌操作")
        if action in ("publish_version", "update_metadata"):
            ns = self._require_namespace(store, target)
            if not actor.can_write(store, ns):
                raise Forbidden("已失去该配置的维护权限")
        elif action in ("access.grant", "access.revoke", "deprecate", "activate", "delete", "publish"):
            if not actor.can_administer(self._require_namespace(store, target)):
                raise Forbidden("仅拥有者可查询该操作")
        elif action in ("account.invite", "account.frozen", "account.active", "account.role",
                        "core_upgrade", "takedown", "takedown_hard", "withdraw_version", "import_site"):
            self.require_admin(actor)

    def _replay(self, store, actor, idem_key, request_hash):
        """Unified idempotent entry for every write op: replay before any business
        check that flips after the first success. Returns the stored response or
        None; raises on key conflicts. Auth validity is enforced again under the
        lock inside _run / _locked_write before anything is applied."""
        if idem_key is None:
            return None
        if not request_hash:
            raise ValidationFailed("幂等键必须绑定请求内容摘要")
        prior = store.find_idempotent(actor.account_id, idem_key)
        if prior is None:
            return None
        self._check_operation_access(store, actor, prior)
        if prior["request_hash"] != request_hash:
            raise IdempotencyConflict("同幂等键绑定了不同的请求内容")
        if prior["status"] == "done":
            return json.loads(prior["response"])
        if prior["status"] == "aborted":
            raise Conflict("同键操作此前未成功完成，请更换幂等键后重试")
        raise IdempotencyConflict("同幂等键的操作仍在进行中")

    def set_writes_paused(self, actor, paused):
        """Local maintenance only. A pause survives restarts and is carried in exports."""
        self.require_admin(actor)

        def change(store):
            if store.get_site_state("writes_paused", False) != paused:
                store.set_site_state("writes_paused", paused)
                store.audit(actor.account_id, actor.token_id, None,
                            "migration.pause" if paused else "migration.resume", {})
            return {"writesPaused": paused, "current": self.volume.read_current()}

        return self._locked_write(actor, change, maintenance=True)

    @staticmethod
    def _require_writable(store):
        if store.get_site_state("writes_paused", False):
            raise Unavailable("迁移期间已停写", "writes_paused")

    def _locked_write(self, actor, fn, *, maintenance=False):
        """Unified entry for permission-management writes: lock -> recover ->
        re-authenticate -> validate + write in ONE transaction (no lock release
        between check and write). fn(store) returns the result."""
        with WriteLock(self.volume.path):
            self._recover_locked()
            self._reauthenticate(actor)
            with self.session() as (conn, store):
                statecheck.verify_committed_state(self.volume, store)
                if not maintenance:
                    self._require_writable(store)
                result = fn(store)
                conn.commit()
                return result

    # -- commit protocol ---------------------------------------------------------
    def _run(self, actor, action, target, idem_key, request_hash, prepare):
        """Prepare the candidate against the latest state under the write lock."""

        self._hook("after_stage")
        with WriteLock(self.volume.path):  # step 2
            self._recover_locked()
            self._reauthenticate(actor)
            return self._commit_locked(actor, action, target, idem_key, request_hash, prepare)

    def _commit_locked(self, actor, action, target, idem_key, request_hash, prepare):
        """Publish under the existing lock, including the one-time format upgrade."""
        with self.session() as (conn, store):
            self._hook("after_lock")
            if action != "site_upgrade":
                self._require_writable(store)
            statecheck.verify_committed_state(self.volume, store)
            replay = self._replay(store, actor, idem_key, request_hash)
            if replay is not None:
                return replay
            candidate = _map_validation_error(prepare, store)
            if isinstance(candidate, dict):
                # An unchanged version is still a successful keyed request.
                if idem_key is not None:
                    self._record_completed(store, actor, action, target, idem_key,
                                           request_hash, candidate)
                    conn.commit()
                return candidate
            generation = self.volume.next_generation()
            registry, packages = self._build_registry(store)
            candidate.apply(registry, packages)
            # Historical imports replace the document, never the target site identity.
            registry["siteId"] = self.volume.format_info()["siteId"]
            # step 3: packages, snapshot, self-verify by re-reading from disk
            written = {}
            for item in candidate.writes():
                category, parts, filename, data = item[0], item[1:-2], item[-2], item[-1]
                self.volume.store_package(category, *parts, filename, data=data)
                url = "%s/%s/%s" % (category, "/".join(parts), filename)
                written[url] = self.volume.package_digest(category, *parts, filename)
            if written != {k: packages[k] for k in written}:
                raise RecoveryFailed("快照包映射与私有包库不一致")
            manifest = {"format": 1, "generation": generation, "createdAt": utcnow(),
                        "reason": action, "actor": actor.account_id,
                        "registrySha256": digest(dumps(registry)),
                        "packages": {k: packages[k] for k in sorted(packages)}}
            previous = self.volume.read_current()
            old = self.volume.read_manifest(previous) if previous else {}
            deleted = set(old.get("deleted", []))
            deleted.update(set(old.get("packages", {})) - packages.keys())
            for ns in store.list_namespaces():
                if ns["status"] == "deleted":
                    deleted.update("profiles/{}/{}/{}".format(ns["id"], v["version"], v["filename"])
                                   for v in store.list_versions(ns["id"]))
            manifest["deleted"] = sorted(deleted)
            from .catalog import build
            catalog = build(self.volume, store, registry, generation, candidate.intent(), action)
            manifest["catalogSha256"] = digest(catalog)
            registry_bytes = dumps(registry)
            sums = dict(packages, **{"registry.json": digest(registry_bytes)})
            checksums = "".join(f"{sums[key]}  {key}\n" for key in sorted(sums)).encode()
            manifest["sumsSha256"] = digest(checksums)
            manifest_bytes = dumps(manifest)
            self.volume.write_snapshot(generation, registry_bytes, manifest_bytes)
            snap = self.volume.snapshot_dir(generation)
            from .util import persist_bytes
            persist_bytes(snap / "catalog.json", catalog)
            persist_bytes(snap / "SHA256SUMS", checksums)
            if digest((snap / "registry.json").read_bytes()) != manifest["registrySha256"]:
                raise RecoveryFailed("快照写入后自校验失败")
            statecheck.verify_snapshot_files(self.volume, generation, disclosure=True)
            self._hook("after_snapshot")
            # step 4: intent only -- operation record carries generation,
            # materialization payload and the pre-generated response
            op_id = uuid.uuid4().hex
            response = {"operation": op_id, "action": action, "target": target,
                        "generation": generation, "result": candidate.result}
            conn.execute("BEGIN IMMEDIATE")
            try:
                store.insert_operation(op_id, actor.account_id, action, target,
                                       idem_key, request_hash, candidate.intent(),
                                       generation, response)
                store.audit(actor.account_id, actor.token_id, target, action + ".intent",
                            candidate.audit_detail)
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
            self._hook("after_db_intent")
        # step 5: the single public switch
        try:
            self.volume.write_current(generation)
        except OSError as exc:
            raise Unavailable("代次指针写入失败，提交挂起，需要恢复: %s" % exc)
        self._hook("after_switch")
        # step 6: materialize + finalize; failure refuses further writes
        try:
            with self.session() as (conn, store):
                conn.execute("BEGIN IMMEDIATE")
                try:
                    candidate.mutate_db(store, actor.account_id)
                    store.finish_operation(op_id, "done", response=response)
                    store.set_site_state(statecheck.COMMITTED_KEY, generation)
                    store.audit(actor.account_id, actor.token_id, target, action,
                                candidate.audit_detail)
                    conn.commit()
                except BaseException:
                    conn.rollback()
                    raise
        except EngineError:
            raise
        except Exception as exc:
            raise Unavailable("代次已切换但落定失败，已拒绝后续写入，需要恢复: %s" % exc)
        self._hook("after_finalize")
        return response

    # -- registry building ----------------------------------------------------
    def _build_registry(self, store):
        core_versions = {}
        packages = {}
        for row in store.list_core_versions():
            url = "core/%s/%s" % (row["version"], row["filename"])
            core_versions[row["version"]] = {"url": url, "sha256": row["sha256"]}
            packages[url] = row["sha256"]
        core = {"versions": core_versions}
        if core_versions:
            core["latest"] = max(core_versions, key=check_version)

        profiles = {}
        blocked = store.get_site_state("withdrawn") or {}
        for ns in store.list_namespaces(include_deleted=False):
            group_versions = {}
            for v in store.list_versions(ns["id"]):
                url = "profiles/%s/%s/%s" % (ns["id"], v["version"], v["filename"])
                if url in blocked:
                    continue
                group_versions[v["version"]] = {
                    "url": url, "sha256": v["sha256"],
                    "compatibleCore": v["compatible_core"],
                    "changes": json.loads(v["changes"]),
                    "name": ns["display_name"] or ns["id"]}
                packages[url] = v["sha256"]
            if not group_versions:
                continue
            group = {"latest": max(group_versions, key=check_version),
                     "versions": group_versions}
            if ns["status"] == "deprecated":
                group["status"] = "deprecated"
            profiles[ns["id"]] = group

        replacements = {}
        for old, move in (store.get_site_state("replacements") or {}).items():
            if move["replacement"] in profiles:
                replacements[old] = move
        archived = store.get_site_state("archived_profiles") or {}
        for group in archived.values():
            for entry in group["versions"].values():
                packages[entry["url"]] = entry["sha256"]
        registry = {"schemaVersion": 1, "name": "api-contract-kit",
                    "core": core, "profiles": profiles}
        if replacements:
            registry["replacements"] = {k: replacements[k] for k in sorted(replacements)}
        if archived:
            registry["archivedProfiles"] = {k: archived[k] for k in sorted(archived)}
        return registry, packages

    # -- profile parsing -------------------------------------------------------
    def _current_core(self, store):
        versions = store.list_core_versions()
        if not versions:
            raise StateConflict("卷中尚无核心版本，请先通过管理 CLI 导入核心")
        return max((v["version"] for v in versions), key=check_version)

    def _parse_profile_blob(self, store, blob, expect_id=None, expect_version=None,
                            require_base=False):
        if len(blob) > contract.MAX_SIZE:
            raise PayloadTooLarge("压缩包过大")
        try:
            files = _map_validation_error(contract.unpack, blob)
        except (BadZipFile, RuntimeError, OSError, EOFError) as exc:
            raise ValidationFailed("无效 ZIP") from exc
        if require_base:
            missing = [name for name in BASE_FILES if name not in files]
            if missing:
                raise ValidationFailed("缺少基础文件: " + ", ".join(missing))
        if "profile.json" not in files:
            raise ValidationFailed("缺少 profile.json")
        meta = _map_validation_error(contract.decode, files["profile.json"])
        if not isinstance(meta, dict) or not {"id", "version"} <= meta.keys():
            raise ValidationFailed("缺少配置 ID 或版本")
        ns_id = _map_validation_error(contract.ident, meta["id"])
        if expect_id is not None and ns_id != expect_id:
            raise ValidationFailed("包内 ID 与请求目标不一致")
        if expect_version is not None and meta["version"] != expect_version:
            raise ValidationFailed("包内版本与请求目标不一致")
        _map_validation_error(check_version, meta["version"])
        core_latest = self._current_core(store)
        _map_validation_error(contract.validate_profile,
                              files, ns_id, meta["version"], core_latest)
        _map_validation_error(contract.check_disclosure, files)
        if require_base and store.get_version(ns_id, meta["version"]) is None:
            _map_validation_error(contract.feature_summary, files["PROFILE.md"])
        canonical = contract.archive(files)
        return files, meta, ns_id, meta["version"], canonical

    def _require_namespace(self, store, ns_id):
        contract.ident(ns_id)
        ns = store.get_namespace(ns_id)
        if ns is None:
            raise NotFound("配置不存在: " + ns_id)
        return ns

    # -- profile operations ------------------------------------------------------
    def publish(self, actor, blob, idem_key=None, request_hash=None):
        """Create a new namespace and publish its first version, atomically.

        Namespace-scoped (collaborator) tokens can never create new IDs."""
        replay = self._write_op(actor, idem_key, request_hash)
        if replay is not None:
            return replay
        if not actor.is_owner_token:
            raise Forbidden("新建配置必须使用账号级令牌")
        with self.session() as (_, store):
            _, meta, ns_id, version, canonical = self._parse_profile_blob(
                store, blob, require_base=True)
        sha = digest(canonical)
        filename = "%s-%s.zip" % (ns_id, version)
        url = "profiles/%s/%s/%s" % (ns_id, version, filename)

        def prepare(store):
            if not contract.compatible(meta["compatibleCore"], self._current_core(store)):
                raise ValidationFailed("Profile 与当前核心不兼容")
            if store.get_namespace(ns_id) is not None or \
                    store.reserved_id_exists(ns_id):
                raise Conflict("ID 已被占用或永久保留: " + ns_id)

            class Cand(Candidate):
                action = "publish"
                result = {"profile": ns_id, "version": version}
                audit_detail = {"profile": ns_id, "version": version,
                                "size": len(canonical), "sha256": sha}

                def apply(self, registry, packages):
                    if ns_id in registry["profiles"] or \
                            ns_id in registry.get("replacements", {}) or \
                            ns_id in registry.get("archivedProfiles", {}):
                        raise Conflict("ID 已被占用或永久保留: " + ns_id)
                    packages[url] = sha
                    registry["profiles"][ns_id] = {
                        "latest": version,
                        "versions": {version: {
                            "url": url, "sha256": sha,
                            "compatibleCore": meta["compatibleCore"],
                            "changes": meta.get("changes", []), "name": meta["name"]}}}

                def intent(self):
                    return {"id": ns_id, "version": version, "filename": filename,
                            "display_name": meta["name"],
                            "compatible_core": meta["compatibleCore"],
                            "changes": meta.get("changes", []),
                            "size": len(canonical), "sha256": sha,
                            "owner": actor.account_id}

                def writes(self):
                    return [("profiles", ns_id, version, filename, canonical)]

            return Cand()

        return self._run(actor, "publish", ns_id, idem_key, request_hash, prepare)

    def publish_version(self, actor, ns_id, version, blob,
                        idem_key=None, request_hash=None):
        replay = self._write_op(actor, idem_key, request_hash)
        if replay is not None:
            return replay
        _map_validation_error(check_version, version)
        with self.session() as (_, store):
            ns = self._require_namespace(store, ns_id)
            if not actor.can_write(store, ns):
                raise Forbidden("没有该配置的写权限")
            if ns["status"] == "deleted":
                raise Gone("配置已删除且不可恢复: " + ns_id)
            parsed = self._parse_profile_blob(store, blob, expect_id=ns_id,
                                              expect_version=version, require_base=True)
        _, meta, _, _, canonical = parsed
        sha = digest(canonical)
        filename = "%s-%s.zip" % (ns_id, version)
        url = "profiles/%s/%s/%s" % (ns_id, version, filename)

        def prepare(store):
            fresh = store.get_namespace(ns_id)
            if fresh is None:
                raise NotFound("配置不存在: " + ns_id)
            if fresh["status"] == "deleted":
                raise Gone("配置已删除且不可恢复: " + ns_id)
            if not actor.can_write(store, fresh):
                raise Forbidden("没有该配置的写权限")
            if not contract.compatible(meta["compatibleCore"], self._current_core(store)):
                raise ValidationFailed("Profile 与当前核心不兼容")

            if url in (store.get_site_state("withdrawn") or {}):
                raise Gone("该版本已撤回，须使用新版本号")
            existing = store.get_version(ns_id, version)
            if existing is not None:
                # 同版本相同内容 -> 幂等成功；不同内容 -> 冲突。版本不可变。
                if existing["sha256"] == sha:
                    return {"operation": None, "action": "publish_version", "target": ns_id,
                            "generation": self.volume.read_current(),
                            "result": {"profile": ns_id, "version": version},
                            "unchanged": True}
                raise Conflict("同版本已存在且内容不同，版本不可覆盖: %s@%s" % (ns_id, version))
            class Cand(Candidate):
                action = "publish_version"
                result = {"profile": ns_id, "version": version}
                audit_detail = {"profile": ns_id, "version": version,
                                "size": len(canonical), "sha256": sha}

                def apply(self, registry, packages):
                    group = registry["profiles"].setdefault(ns_id, {"versions": {}})
                    if fresh["status"] == "deprecated":
                        group["status"] = "deprecated"
                    if version in group["versions"]:
                        raise Conflict("同版本已存在，版本不可覆盖: %s@%s" % (ns_id, version))
                    packages[url] = sha
                    group["versions"][version] = {
                        "url": url, "sha256": sha,
                        "compatibleCore": meta["compatibleCore"],
                        "changes": meta.get("changes", []),
                        "name": fresh["display_name"] or ns_id}
                    group["latest"] = max(group["versions"], key=check_version)

                def intent(self):
                    return {"id": ns_id, "version": version, "filename": filename,
                            "display_name": meta["name"],
                            "compatible_core": meta["compatibleCore"],
                            "changes": meta.get("changes", []),
                            "size": len(canonical), "sha256": sha}

                def writes(self):
                    return [("profiles", ns_id, version, filename, canonical)]

            return Cand()

        return self._run(actor, "publish_version", ns_id, idem_key, request_hash, prepare)

    def deprecate(self, actor, ns_id, idem_key=None, request_hash=None):
        return self._lifecycle(actor, ns_id, "deprecated", "deprecate", idem_key, request_hash)

    def activate(self, actor, ns_id, idem_key=None, request_hash=None):
        return self._lifecycle(actor, ns_id, "active", "activate", idem_key, request_hash)

    def _lifecycle(self, actor, ns_id, target_status, action, idem_key, request_hash):
        replay = self._write_op(actor, idem_key, request_hash)
        if replay is not None:
            return replay
        with self.session() as (_, store):
            ns = self._require_namespace(store, ns_id)
            if action != "takedown" and not actor.can_administer(ns):
                raise Forbidden("仅所有者可执行 " + action)
            if ns["status"] == "deleted":
                raise Gone("配置已删除且不可恢复: " + ns_id)
            if ns["status"] == target_status:
                raise StateConflict("配置已是目标状态: " + target_status)
            previous = ns["status"]

        def prepare(store):
            fresh = store.get_namespace(ns_id)
            if fresh is None:
                raise NotFound("配置不存在: " + ns_id)
            if fresh["status"] == "deleted":
                raise Gone("配置已删除且不可恢复: " + ns_id)
            if action != "takedown" and not actor.can_administer(fresh):
                raise Forbidden("仅所有者可执行 " + action)
            if fresh["status"] == target_status:
                raise StateConflict("配置已是目标状态: " + target_status)

            class Cand(Candidate):
                result = {"profile": ns_id, "status": target_status}
                audit_detail = {"profile": ns_id, "from": previous, "to": target_status}

                def apply(self, registry, packages):
                    group = registry["profiles"].get(ns_id)
                    if group is None:
                        raise StateConflict("配置没有公开版本: " + ns_id)
                    if target_status == "deprecated":
                        group["status"] = "deprecated"
                    else:
                        group.pop("status", None)

                def intent(self):
                    return {"id": ns_id, "status": target_status}

            Cand.action = action
            return Cand()

        return self._run(actor, action, ns_id, idem_key, request_hash, prepare)

    def delete(self, actor, ns_id, confirm=False, idem_key=None, request_hash=None, *, takedown=False):
        if takedown:
            self.require_admin(actor)
        replay = self._write_op(actor, idem_key, request_hash)
        if replay is not None:
            return replay
        if not confirm:
            raise ValidationFailed("删除不可逆，必须提供显式确认参数")
        with self.session() as (_, store):
            ns = self._require_namespace(store, ns_id)
            if not takedown and not actor.can_administer(ns):
                raise Forbidden("仅所有者可删除")
            if ns["status"] == "deleted":
                raise Gone("配置已删除且不可恢复: " + ns_id)
        prefix = "profiles/%s/" % ns_id

        def prepare(store):
            fresh = store.get_namespace(ns_id)
            if fresh is None:
                raise NotFound("配置不存在: " + ns_id)
            if fresh["status"] == "deleted":
                raise Gone("配置已删除且不可恢复: " + ns_id)
            if not takedown and not actor.can_administer(fresh):
                raise Forbidden("仅所有者可删除")

            class Cand(Candidate):
                action = "takedown_hard" if takedown else "delete"
                result = {"profile": ns_id, "status": "deleted"}
                audit_detail = {"profile": ns_id, "note": "对外删除，私有保留"}

                def apply(self, registry, packages):
                    registry["profiles"].pop(ns_id, None)
                    for key in [k for k in packages if k.startswith(prefix)]:
                        packages.pop(key)
                    retired = {k: v for k, v in registry.get("replacements", {}).items()
                               if v["replacement"] == ns_id}
                    if retired:
                        registry["replacements"] = {
                            k: v for k, v in registry["replacements"].items()
                            if v["replacement"] != ns_id}
                        if not registry["replacements"]:
                            registry.pop("replacements")

                def intent(self):
                    return {"id": ns_id}

            return Cand()

        return self._run(actor, "takedown_hard" if takedown else "delete", ns_id, idem_key, request_hash, prepare)

    def update_metadata(self, actor, ns_id, display_name=None, description=None,
                        tags=None, idem_key=None, request_hash=None, *, maintainers=None):
        replay = self._write_op(actor, idem_key, request_hash)
        if replay is not None:
            return replay
        with self.session() as (_, store):
            ns = self._require_namespace(store, ns_id)
            if not actor.can_write(store, ns):
                raise Forbidden("没有该配置的写权限")
            if ns["status"] == "deleted":
                raise Gone("配置已删除且不可恢复: " + ns_id)
        if any(value is not None and not isinstance(value, str) for value in (display_name, description)):
            raise ValidationFailed("展示字段必须为字符串")
        if display_name is not None and not str(display_name).strip():
            raise ValidationFailed("显示名称不能为空")
        if tags is not None and (not isinstance(tags, list)
                                 or not all(isinstance(t, str) for t in tags)):
            raise ValidationFailed("标签必须是字符串数组")
        clean_tags = None if tags is None else [t.strip() for t in tags if t.strip()]
        if maintainers is not None:
            if not isinstance(maintainers, list) or not all(
                    isinstance(name, str) and name.strip() for name in maintainers):
                raise ValidationFailed("维护者必须是非空显示名组成的数组")
            maintainers = list(dict.fromkeys(name.strip() for name in maintainers))

        def prepare(store):
            fresh = store.get_namespace(ns_id)
            if fresh is None:
                raise NotFound("配置不存在: " + ns_id)
            if fresh["status"] == "deleted":
                raise Gone("配置已删除且不可恢复: " + ns_id)
            if not actor.can_write(store, fresh):
                raise Forbidden("没有该配置的写权限")
            new_name = fresh["display_name"] if display_name is None \
                else str(display_name).strip()
            new_desc = fresh["description"] if description is None \
                else str(description).strip()
            new_tags = json.loads(fresh["tags"]) if clean_tags is None else clean_tags
            if maintainers is not None and not actor.can_administer(fresh):
                raise Forbidden("仅所有者可设置公开维护者")
            names = json.loads(fresh["maintainers"]) if maintainers is None else maintainers

            contract.check_metadata([new_name, new_desc, new_tags, names])

            class Cand(Candidate):
                action = "update_metadata"
                result = {"profile": ns_id}
                audit_detail = {"profile": ns_id, "fields": [k for k, value in (
                    ("display_name", display_name), ("description", description),
                    ("tags", tags), ("maintainers", maintainers)) if value is not None]}

                def apply(self, registry, packages):
                    group = registry["profiles"].get(ns_id)
                    if group is None:
                        raise StateConflict("配置没有公开版本: " + ns_id)
                    if display_name is not None:
                        for entry in group["versions"].values():
                            entry["name"] = new_name

                def intent(self):
                    return {"id": ns_id, "display_name": new_name,
                            "description": new_desc, "tags": new_tags, "maintainers": names}

            return Cand()

        return self._run(actor, "update_metadata", ns_id, idem_key, request_hash, prepare)

    # -- admin operations ---------------------------------------------------------
    def bootstrap_admin(self, label, account_id=None):
        """First admin account at volume init; refused once any account exists."""
        with WriteLock(self.volume.path):
            with self.session() as (conn, store):
                self._require_writable(store)
                count = conn.execute("SELECT COUNT(*) c FROM accounts").fetchone()["c"]
                if count:
                    raise StateConflict("卷已存在账号，不能重复引导管理员")
                _map_validation_error(contract.check_metadata, label, "author")
                account_id = account_id or uuid.uuid4().hex[:12]
                plain = new_token()
                token_id = uuid.uuid4().hex
                store.create_account(account_id, label, is_admin=True)
                store.add_token(token_id, account_id, None,
                                digest(plain.encode("utf-8")), "bootstrap")
                store.audit(None, None, None, "volume.init",
                            {"admin": account_id, "label": label})
                conn.commit()
        return account_id, token_id, plain

    def set_access(self, owner, namespace, account_id, active, *, convert_legacy=False,
                   idem_key=None, request_hash=None):
        def change(store):
            ns = self._require_namespace(store, namespace)
            if not owner.can_administer(ns):
                raise Forbidden("仅拥有者可管理维护权限")
            if ns["status"] == "deleted":
                raise Gone("配置已删除")
            if idem_key:
                prior = self._replay(store, owner, idem_key, request_hash)
                if prior is not None:
                    return prior
            account = store.get_account(account_id)
            if not account:
                raise NotFound("目标账号不存在")
            if account_id == owner.account_id or (active and account["status"] != "active"):
                raise StateConflict("不能授权给自己或冻结账号")
            if active and not convert_legacy and account_id in store.legacy_accounts(namespace):
                raise StateConflict("已有旧协作者令牌，请确认转换")
            revoked = store.revoke_tokens_for(account_id=account_id, namespace=namespace,
                                             reason="access converted" if active else "access revoked")
            store.set_profile_access(namespace, account_id, owner.account_id, active)
            result = {"profile": namespace, "account": account_id, "active": active, "revokedTokens": revoked}
            action = "access.grant" if active else "access.revoke"
            if idem_key:
                self._record_completed(store, owner, action, namespace, idem_key, request_hash, result)
            store.audit(owner.account_id, owner.token_id, namespace, action, result)
            return result

        return self._locked_write(owner, change)

    def set_role(self, admin, account_id, role, *, idem_key=None, request_hash=None):
        self.require_admin(admin)
        if role not in ("admin", "author") or account_id == admin.account_id:
            raise StateConflict("角色无效或不能变更自身角色")

        def change(store):
            if idem_key:
                prior = self._replay(store, admin, idem_key, request_hash)
                if prior is not None:
                    if role == "admin":
                        raise IdempotencyConflict("管理员令牌已签发，请查询操作状态")
                    return prior
            account = store.get_account(account_id)
            if not account:
                raise NotFound("目标账号不存在")
            promote = role == "admin"
            if account["status"] != "active" or bool(account["is_admin"]) == promote:
                raise StateConflict("账号已冻结或已是目标角色")
            # The caller is a different live administrator, reauthenticated in the lock.
            store.conn.execute("UPDATE accounts SET is_admin=? WHERE id=?", (int(promote), account_id))
            result = {"account": account_id, "role": role}
            if promote:
                store.conn.execute(
                    "UPDATE tokens SET revoked_at=?, revoked_reason='role changed' "
                    "WHERE account_id=? AND namespace IS NULL AND revoked_at IS NULL",
                    (utcnow(), account_id))
                token_id, plain = uuid.uuid4().hex, new_token()
                store.add_token(token_id, account_id, None, digest(plain.encode("utf-8")), "administrator")
                result["tokenId"] = token_id
            if idem_key:
                self._record_completed(store, admin, "account.role", account_id, idem_key, request_hash, result)
            store.audit(admin.account_id, admin.token_id, None, "account.role", result)
            return {**result, "token": plain} if promote else result

        return self._locked_write(admin, change)

    def create_account(self, admin, label, account_id=None, make_admin=False, *, idem_key=None, request_hash=None):
        self.require_admin(admin)
        _map_validation_error(contract.check_metadata, label, "author")
        account_id = account_id or uuid.uuid4().hex[:12]
        plain = new_token()
        token_id = uuid.uuid4().hex

        def fn(store):
            if idem_key and self._replay(store, admin, idem_key, request_hash):
                raise IdempotencyConflict("账号已创建，请查询令牌状态")
            if store.get_account(account_id) is not None:
                raise Conflict("账号已存在: " + account_id)
            store.create_account(account_id, label, is_admin=make_admin)
            store.add_token(token_id, account_id, None,
                            digest(plain.encode("utf-8")), "initial")
            if idem_key:
                self._record_completed(store, admin, "account.invite", account_id, idem_key, request_hash,
                                       {"account": account_id, "tokenId": token_id})
            store.audit(admin.account_id, admin.token_id, None,
                        "account.invite", {"account": account_id, "label": label,
                                           "admin": make_admin})
        self._locked_write(admin, fn)
        return account_id, plain

    def issue_token(self, actor, account_id, namespace=None, label="", idem_key=None, request_hash=None):
        plain = new_token()
        token_id = uuid.uuid4().hex

        def fn(store):
            account = store.get_account(account_id)
            if account is None:
                raise NotFound("账号不存在: " + account_id)
            if account["status"] != "active":
                raise StateConflict("账号不可用")
            if namespace is not None:
                ns = self._require_namespace(store, namespace)
                if not actor.can_administer(ns):
                    raise Forbidden("仅所有者可签发该配置的协作者令牌")
                if ns["status"] == "deleted":
                    raise Gone("配置已删除且不可恢复: " + namespace)
                if store.profile_access(namespace, account_id) is not None:
                    raise StateConflict("该项目与账号已使用账号授权，请勿重复签发旧令牌")
            else:
                self.require_admin(actor)
            if idem_key:
                if self._replay(store, actor, idem_key, request_hash):
                    raise IdempotencyConflict("令牌已签发，请撤销后重新签发")
                self._record_completed(store, actor, "issue", namespace or account_id, idem_key,
                                        request_hash, {"account": account_id, "tokenId": token_id})
            store.add_token(token_id, account_id, namespace,
                            digest(plain.encode("utf-8")), label)
            store.audit(actor.account_id, actor.token_id, namespace,
                        "token.issue", {"token": token_id, "account": account_id,
                                        "namespace": namespace})
        self._locked_write(actor, fn)
        return token_id, plain

    def _record_completed(self, store, actor, action, target, key, request_hash, response):
        operation = uuid.uuid4().hex
        store.insert_operation(operation, actor.account_id, action, target, key, request_hash,
                               {}, self.volume.read_current(), response)
        store.finish_operation(operation, "done", response=response)

    def revoke_token(self, actor, token_id, reason="revoked", namespace=None,
                     idem_key=None, request_hash=None):
        def fn(store):
            row = store.get_token(token_id)
            if row is None:
                raise NotFound("令牌不存在: " + token_id)
            if namespace is not None and row["namespace"] != namespace:
                raise Forbidden("令牌范围不匹配")
            if actor.namespace is not None:
                raise Forbidden("协作者不能撤销令牌")
            if namespace is not None:
                ns = self._require_namespace(store, namespace)
                if not actor.can_administer(ns):
                    raise Forbidden("仅所有者可撤销该配置的协作者令牌")
            if not actor.is_admin:
                if row["namespace"] is not None:
                    ns = self._require_namespace(store, row["namespace"])
                    if not actor.can_administer(ns):
                        raise Forbidden("仅所有者可撤销该配置的协作者令牌")
                elif row["account_id"] != actor.account_id:
                    raise Forbidden("不能撤销他人的账号令牌")
            if idem_key and self._replay(store, actor, idem_key, request_hash):
                return
            if row["namespace"] is None and row["revoked_at"] is None:
                account = store.get_account(row["account_id"])
                if account["is_admin"] and account["status"] == "active":
                    other = store.conn.execute(
                        "SELECT 1 FROM tokens t JOIN accounts a ON a.id=t.account_id "
                        "WHERE a.is_admin=1 AND a.status='active' AND t.namespace IS NULL "
                        "AND t.revoked_at IS NULL AND t.id<>? LIMIT 1", (token_id,)).fetchone()
                    if not other:
                        raise StateConflict("不能撤销最后一个可用管理员令牌")
            if idem_key:
                self._record_completed(store, actor, "revoke", namespace or token_id, idem_key,
                                        request_hash, {"revoked": token_id})
            store.revoke_token(token_id, reason)
            store.audit(actor.account_id, actor.token_id, row["namespace"],
                        "token.revoke", {"token": token_id, "reason": reason})
        self._locked_write(actor, fn)

    def set_account_status(self, admin, account_id, status, *, idem_key=None, request_hash=None):
        self.require_admin(admin)

        def fn(store):
            if idem_key and self._replay(store, admin, idem_key, request_hash):
                return
            if status not in ("active", "frozen"):
                raise ValidationFailed("账号状态无效")
            if admin.account_id == account_id:
                raise StateConflict("不能冻结当前管理员账号")
            if store.get_account(account_id) is None:
                raise NotFound("账号不存在: " + account_id)
            if idem_key:
                self._record_completed(store, admin, "account." + status, account_id, idem_key, request_hash,
                                       {"account": account_id, "status": status})
            store.set_account_status(account_id, status)
            if status == "frozen":
                store.revoke_tokens_for(account_id=account_id, reason="account frozen")
            store.audit(admin.account_id, admin.token_id, None,
                        "account." + status, {"account": account_id})
        self._locked_write(admin, fn)

    def withdraw_version(self, admin, pid, version, *, idem_key=None, request_hash=None):
        """Permanently suppress a single active or archived version."""
        self.require_admin(admin)
        _map_validation_error(contract.ident, pid)
        _map_validation_error(check_version, version)
        url = f"profiles/{pid}/{version}/{pid}-{version}.zip"

        def prepare(store):
            if url in (store.get_site_state("withdrawn") or {}):
                raise Gone("版本已撤回")
            registry, packages = self._build_registry(store)
            if url not in packages:
                raise NotFound("未找到可撤回版本")
            payload = {"id": pid, "version": version, "url": url, "sha256": packages[url]}

            class Withdraw(Candidate):
                action = "withdraw_version"
                result = {"profile": pid, "version": version, "withdrawn": True}
                audit_detail = payload

                def apply(self, registry, packages):
                    groups = registry["profiles"] if pid in registry["profiles"] else registry["archivedProfiles"]
                    remove_version(groups, pid, version)
                    packages.pop(url)
                    if not registry.get("archivedProfiles"):
                        registry.pop("archivedProfiles", None)
                    if pid not in registry["profiles"]:
                        moves = registry.get("replacements", {})
                        for old in [key for key, value in moves.items() if value["replacement"] == pid]:
                            del moves[old]
                        if not moves:
                            registry.pop("replacements", None)

                def intent(self):
                    return payload

            return Withdraw()

        return self._run(admin, "withdraw_version", pid, idem_key, request_hash, prepare)

    def takedown(self, admin, ns_id, hard=False, idem_key=None, request_hash=None):
        self.require_admin(admin)
        if hard:
            return self.delete(admin, ns_id, confirm=True, takedown=True,
                               idem_key=idem_key, request_hash=request_hash)
        return self._lifecycle(admin, ns_id, "deprecated", "takedown", idem_key, request_hash)

    def import_site(self, admin, record, archive, owners):
        from .migration import validated_site
        self.require_admin(admin)
        registry, files = validated_site(self, record, archive, owners)

        def prepare(store):
            if self.volume.read_current() or store.list_namespaces() or store.list_core_versions():
                raise StateConflict("仅允许首次导入空卷")
            for owner in owners.values():
                account = store.get_account(owner)
                if not account or account["status"] != "active":
                    raise ValidationFailed("所有者账号不存在或已冻结")

            class Import(Candidate):
                action = "import_site"
                result = {"profiles": sorted(owners)}
                audit_detail = {"record": record.name, "owners": owners}

                def apply(self, target, packages):
                    target.clear()
                    target.update(registry)
                    packages.update({path: digest(data) for path, data in files.items()})

                def intent(self):
                    return {"registry": registry, "owners": owners,
                            "sizes": {path: len(data) for path, data in files.items()}}

                def writes(self):
                    for path, data in files.items():
                        yield (*path.split("/"), data)

            return Import()

        return self._run(admin, "import_site", record.name, None, None, prepare)

    def core_upgrade(self, admin, blob, idem_key=None, request_hash=None):
        replay = self._write_op(admin, idem_key, request_hash)
        if replay is not None:
            return replay
        self.require_admin(admin)
        version = self._validate_core_zip(blob)
        filename = "api-contract-kit-%s.zip" % version
        url = "core/%s/%s" % (version, filename)
        sha = digest(blob)

        def prepare(store):
            if store.get_core_version(version) is not None:
                raise Conflict("同版本核心已存在，不可覆盖: " + version)

            class Cand(Candidate):
                action = "core_upgrade"
                result = {"core": version}
                audit_detail = {"core": version, "size": len(blob), "sha256": sha}

                def apply(self, registry, packages):
                    if version in registry["core"]["versions"]:
                        raise Conflict("同版本核心已存在，不可覆盖: " + version)
                    packages[url] = sha
                    registry["core"]["versions"][version] = {"url": url, "sha256": sha}
                    registry["core"]["latest"] = max(registry["core"]["versions"],
                                                     key=check_version)

                def intent(self):
                    return {"version": version, "filename": filename,
                            "size": len(blob), "sha256": sha}

                def writes(self):
                    return [("core", version, filename, blob)]

            return Cand()

        return self._run(admin, "core_upgrade", "core:" + version, idem_key, request_hash, prepare)

    def _validate_core_zip(self, blob):
        try:
            version, _ = _map_validation_error(contract.unpack_core, blob)
            return version
        except (BadZipFile, RuntimeError, OSError, EOFError) as exc:
            raise ValidationFailed("核心包不是合法的 ZIP") from exc

    # -- read models ------------------------------------------------------------
    def identity(self, actor, *, admin_api=False):
        with self.session() as (_, store):
            owned, maintained = [], []
            for ns in store.list_namespaces(include_deleted=False):
                if actor.can_administer(ns):
                    owned.append(ns["id"])
                elif actor.can_write(store, ns):
                    maintained.append(ns["id"])
            capabilities = ["account-access"]
            if admin_api:
                capabilities.append("admin-api")
            return {"siteId": self.volume.format_info()["siteId"],
                    "account": actor.account_id, "admin": actor.is_admin, "namespace": actor.namespace,
                    "owned": owned, "maintained": maintained, "capabilities": capabilities}

    def access(self, actor, namespace):
        with self.session() as (_, store):
            ns = self._require_namespace(store, namespace)
            if not actor.can_administer(ns):
                raise Forbidden("仅拥有者可查看授权")
            if ns["status"] == "deleted":
                raise Gone("配置已删除")
            return {"profile": namespace, "maintainers": store.list_access(namespace),
                    "legacy": store.legacy_accounts(namespace)}

    def accounts(self, actor):
        self.require_admin(actor)
        with self.session() as (conn, _):
            return [dict(row) for row in conn.execute(
                "SELECT id, label, is_admin, status, created_at FROM accounts ORDER BY created_at")]

    def tokens(self, actor, account=None):
        if not actor.is_admin:
            if account is not None and account != actor.account_id:
                raise Forbidden("只能查询自己的令牌")
            account = actor.account_id
        with self.session() as (_, store):
            rows = store.list_tokens(account_id=account)
            if actor.namespace is not None:
                rows = [row for row in rows if row["id"] == actor.token_id]
            return [{"id": r["id"], "account": r["account_id"], "namespace": r["namespace"],
                     "label": r["label"], "createdAt": r["created_at"],
                     "lastUsedAt": r["last_used_at"],
                     "status": "revoked" if r["revoked_at"] else "active"} for r in rows]

    def admin_request(self, actor, key):
        self.require_admin(actor)
        with self.session() as (_, store):
            op = store.find_idempotent(actor.account_id, key)
            if not op:
                raise NotFound("管理操作不存在或已过期")
            if op["action"] not in ("account.invite", "account.frozen", "account.active", "account.role",
                                   "issue", "revoke", "core_upgrade", "takedown", "takedown_hard", "withdraw_version"):
                raise NotFound("管理操作不存在或已过期")
            return {"operation": op["id"], "status": op["status"], "generation": op["target_generation"],
                    "result": json.loads(op["response"]) if op["status"] == "done" else None}

    def pending_operations(self):
        with self.session() as (_, store):
            return [dict(r) for r in store.list_pending_operations()]

    def get_operation(self, actor, op_id):
        with self.session() as (_, store):
            op = store.get_operation(op_id)
            if op is None:
                raise NotFound("操作不存在: " + op_id)
            if not actor.is_admin:
                self._check_operation_access(store, actor, op)
            if not actor.is_admin and op["account_id"] != actor.account_id:
                raise Forbidden("只能查看自己的操作")
            return {k: (json.loads(op[k]) if k == "response" and op[k] else op[k])
                    for k in op.keys()}

    def profile_status(self, actor, ns_id):
        with self.session() as (_, store):
            ns = self._require_namespace(store, ns_id)
            if not actor.is_admin and not actor.can_write(store, ns):
                raise Forbidden("没有该配置的读权限")
            blocked = store.get_site_state("withdrawn") or {}
            withdrawn = [v["version"] for v in store.list_versions(ns_id)
                         if f"profiles/{ns_id}/{v['version']}/{v['filename']}" in blocked]
            return {"profile": ns_id, "status": ns["status"], "withdrawn": withdrawn,
                    "displayName": ns["display_name"], "description": ns["description"],
                    "tags": json.loads(ns["tags"]),
                    "maintainers": json.loads(ns["maintainers"]),
                    "versions": [v["version"] for v in store.list_versions(ns_id)],
                    "current": self.volume.read_current()}

    def status(self):
        with self.session() as (_, store):
            current = self.volume.read_current()
            manifest = self.volume.read_manifest(current) if current else None
            namespaces = store.list_namespaces(include_deleted=True)
            return {"format": 1, "siteId": self.volume.format_info()["siteId"], "current": current,
                    "coreVersions": [v["version"] for v in store.list_core_versions()],
                    "profiles": {n["id"]: n["status"] for n in namespaces},
                    "pendingOperations": len(store.list_pending_operations()),
                    "publicPackages": len(manifest["packages"]) if manifest else 0}
