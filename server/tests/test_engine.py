"""Phase A engine tests: publish, lifecycle, idempotency, concurrency, fault
injection, recovery and backup restore. All on temporary volumes with
fictional material."""
import json
import tempfile
import threading
import unittest
from pathlib import Path

from helpers import (VolumeCase, fictional_core_zip, fictional_profile_files,
                     profile_zip)
from registryd import ack_contract as contract
from registryd import backup
from registryd.errors import (Conflict, EngineError, Forbidden, Gone,
                              IdempotencyConflict, NotFound, RecoveryFailed,
                              StateConflict, Unauthorized, Unavailable,
                              ValidationFailed)
from registryd.util import digest
from registryd.volume import Volume


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.case = VolumeCase(self._tmp.name)
        self.addCleanup(self.case.cleanup)
        self.engine = self.case.engine


class VolumeTest(Base):
    def test_layout_and_pointer(self):
        vol = self.engine.volume
        self.assertEqual(vol.read_current(), "000001")
        registry = vol.read_registry("000001")
        self.assertEqual(registry["schemaVersion"], 1)
        self.assertEqual(registry["core"]["latest"], "1.0.0")
        manifest = vol.read_manifest("000001")
        self.assertEqual(set(manifest["packages"]),
                         {"core/1.0.0/api-contract-kit-1.0.0.zip"})

    def test_uninitialized_volume_refused(self):
        from registryd.engine import Engine
        with self.assertRaises(Unavailable):
            Engine(str(Path(self._tmp.name) / "empty")).open()


class AuthTest(Base):
    def test_bootstrap_admin_and_invite(self):
        account, actor = self.case.invite("作者乙")
        self.assertEqual(actor.account_id, account)
        self.assertFalse(actor.is_admin)

    def test_bad_token_unauthorized(self):
        with self.assertRaises(Unauthorized):
            self.engine.authenticate("ack_nope")
        with self.assertRaises(Unauthorized):
            self.engine.authenticate("garbage")

    def test_revoked_and_frozen(self):
        account, plain = self.engine.create_account(self.case.admin, "作者丙")
        with self.engine.session() as (_, store):
            rows = store.list_tokens(account)
        self.engine.revoke_token(self.case.admin, rows[0]["id"])
        with self.assertRaises(Unauthorized):
            self.engine.authenticate(plain)
        # frozen account loses access even with a fresh token
        account2, plain2 = self.engine.create_account(self.case.admin, "作者丁")
        self.engine.set_account_status(self.case.admin, account2, "frozen")
        with self.assertRaises(Forbidden):
            self.engine.authenticate(plain2)

    def test_access_revocation_blocks_replay_and_result_and_preserves_other_projects(self):
        owner = self.case.invite("作者")[1]
        maintainer = self.case.invite("维护者")[1]
        for pid in ("sample", "other"):
            self.case.publish(owner, pid, "1.0.0")
            self.engine.set_access(owner, pid, maintainer.account_id, True)
        self.engine.update_metadata(owner, "sample", maintainers=["公开署名"])
        blob = profile_zip(self.engine, "sample", "1.1.0")
        args = (maintainer, "sample", "1.1.0", blob, "original", digest(blob))
        result = self.engine.publish_version(*args)
        self.engine.set_access(owner, "sample", maintainer.account_id, False)
        with self.assertRaises(Forbidden):
            self.engine.publish_version(*args)
        with self.assertRaises(Forbidden):
            self.engine.get_operation(maintainer, result["operation"])
        self.assertEqual(self.engine.profile_status(owner, "sample")["maintainers"], ["公开署名"])
        self.assertEqual(self.engine.identity(maintainer)["maintained"], ["other"])
        self.engine.delete(owner, "other", confirm=True)
        self.assertEqual(self.engine.identity(maintainer)["maintained"], [])

    def test_revocation_between_preflight_and_commit(self):
        owner = self.case.invite("作者")[1]
        maintainer = self.case.invite("维护者")[1]
        self.case.publish(owner, "sample", "1.0.0")
        self.engine.set_access(owner, "sample", maintainer.account_id, True)
        current = self.engine.volume.read_current()
        self.engine.hooks["after_stage"] = lambda _: self.engine.set_access(owner, "sample", maintainer.account_id, False)
        with self.assertRaises(Forbidden):
            self.engine.publish_version(maintainer, "sample", "1.1.0", profile_zip(self.engine, "sample", "1.1.0"))
        self.assertEqual(self.engine.volume.read_current(), current)

    def test_collaborator_scope(self):
        owner = self.case.invite("所有者")[1]
        self.case.publish(owner, "acme-alpha", "1.0.0")
        collaborator_account, _ = self.case.invite("协作者")
        _, plain = self.engine.issue_token(owner, collaborator_account,
                                           namespace="acme-alpha")
        scoped = self.engine.authenticate(plain)
        self.assertEqual(scoped.namespace, "acme-alpha")
        # scoped token cannot touch another ID or lifecycle ops
        self.case.publish(owner, "acme-beta", "1.0.0")
        with self.assertRaises(Forbidden):
            self.engine.deprecate(scoped, "acme-beta")
        with self.assertRaises(Forbidden):
            self.engine.delete(scoped, "acme-alpha", confirm=True)
        # scoped token CANNOT create new IDs (P1-4)
        with self.assertRaises(Forbidden):
            self.case.publish(scoped, "acme-gamma", "1.0.0")
        # but can publish a new version on its own ID
        blob = profile_zip(self.engine, "acme-alpha", "1.1.0")
        response = self.engine.publish_version(scoped, "acme-alpha", "1.1.0", blob)
        self.assertEqual(response["result"]["version"], "1.1.0")

    def test_revoked_or_frozen_token_cannot_write(self):
        owner = self.case.invite("所有者")[1]
        self.case.publish(owner, "acme-rev", "1.0.0")
        # 撤销先完成，等待中的（甚至尚未开始的）写入在锁内重新鉴权时被拒绝
        self.engine.revoke_token(self.case.admin, owner.token_id)
        blob = profile_zip(self.engine, "acme-rev", "1.1.0")
        with self.assertRaises(Unauthorized):
            self.engine.publish_version(owner, "acme-rev", "1.1.0", blob)
        # 冻结同理
        owner2 = self.case.invite("所有者二")[1]
        self.case.publish(owner2, "acme-frz", "1.0.0")
        self.engine.set_account_status(self.case.admin, owner2.account_id, "frozen")
        blob2 = profile_zip(self.engine, "acme-frz", "1.1.0")
        with self.assertRaises(Forbidden):
            self.engine.publish_version(owner2, "acme-frz", "1.1.0", blob2)

    def test_revoked_owner_cannot_issue_collaborator_token(self):
        owner = self.case.invite("所有者")[1]
        self.case.publish(owner, "acme-iss", "1.0.0")
        collaborator, _ = self.case.invite("协作者")
        self.engine.revoke_token(self.case.admin, owner.token_id)
        with self.assertRaises(Unauthorized):
            self.engine.issue_token(owner, collaborator, namespace="acme-iss")

    def test_frozen_account_cannot_issue_tokens(self):
        owner = self.case.invite("所有者")[1]
        admin2_account, admin2_plain = self.engine.create_account(
            self.case.admin, "管理员乙", make_admin=True)
        admin2 = self.engine.authenticate(admin2_plain)
        self.case.publish(owner, "acme-fz", "1.0.0")
        collaborator, _ = self.case.invite("协作者")
        self.engine.set_account_status(self.case.admin, owner.account_id, "frozen")
        with self.assertRaises(Forbidden):
            self.engine.issue_token(owner, collaborator, namespace="acme-fz")
        # 已冻结账号的管理员令牌同样失效
        self.engine.set_account_status(self.case.admin, admin2_account, "frozen")
        with self.assertRaises(Forbidden):
            self.engine.create_account(admin2, "丙")

    def test_issue_token_rejects_deleted_profile(self):
        owner = self.case.invite("所有者")[1]
        self.case.publish(owner, "acme-del", "1.0.0")
        collaborator, _ = self.case.invite("协作者")
        self.engine.delete(owner, "acme-del", confirm=True)
        with self.assertRaises(Gone):
            self.engine.issue_token(owner, collaborator, namespace="acme-del")

    def test_write_lock_is_cross_process(self):
        import subprocess
        import sys
        server_dir = str(Path(__file__).resolve().parents[1])
        child = subprocess.Popen(
            [sys.executable, "-B", "-c",
             "import time, sys; sys.path.insert(0, sys.argv[1]);"
             " from registryd.volume import WriteLock;"
             " WriteLock(sys.argv[2]).acquire(); print(1, flush=True); sys.stdin.read()",
             server_dir, self._tmp.name],
            cwd=server_dir, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        try:
            self.assertEqual(child.stdout.readline(), b"1\n")
            from registryd.volume import WriteLock
            with self.assertRaises(Unavailable):
                WriteLock(self._tmp.name).acquire(timeout=1)
        finally:
            child.communicate(timeout=10)


class PublishTest(Base):
    def test_publish_and_registry_shape(self):
        author = self.case.invite()[1]
        response = self.case.publish(author, "acme-client", "1.0.0", name="ACME 客户端")
        self.assertEqual(response["generation"], "000002")
        registry = self.engine.volume.read_registry("000002")
        group = registry["profiles"]["acme-client"]
        self.assertEqual(group["latest"], "1.0.0")
        entry = group["versions"]["1.0.0"]
        self.assertEqual(entry["name"], "ACME 客户端")
        self.assertEqual(entry["compatibleCore"], ">=1.0.0 <2.0.0")
        manifest = self.engine.volume.read_manifest("000002")
        key = "profiles/acme-client/1.0.0/acme-client-1.0.0.zip"
        self.assertIn(key, manifest["packages"])
        # deterministic canonical bytes: repack equals published bytes
        published = self.engine.volume.package_path("profiles", "acme-client", "1.0.0",
                                                    "acme-client-1.0.0.zip").read_bytes()
        self.assertEqual(digest(published), entry["sha256"])

    def test_reserved_and_generic_ids(self):
        author = self.case.invite()[1]
        self.case.publish(author, "acme-once", "1.0.0")
        again = profile_zip(self.engine, "acme-once", "1.0.1")
        with self.assertRaises(Conflict):
            self.engine.publish(author, again)
        with self.assertRaises((Conflict, ValidationFailed)):
            self.engine.publish(author, profile_zip(self.engine, "generic", "1.0.0"))

    def test_publish_version_rules(self):
        author = self.case.invite()[1]
        self.case.publish(author, "acme-web", "1.0.0")
        same = profile_zip(self.engine, "acme-web", "1.0.0", changes=["篡改"])
        with self.assertRaises(Conflict):
            self.engine.publish_version(author, "acme-web", "1.0.0", same)
        mismatch = profile_zip(self.engine, "acme-web", "1.2.0")
        with self.assertRaises(ValidationFailed):
            self.engine.publish_version(author, "acme-web", "1.3.0", mismatch)
        ok = profile_zip(self.engine, "acme-web", "1.2.0")
        self.engine.publish_version(author, "acme-web", "1.2.0", ok)
        registry = self.engine.volume.read_registry(self.engine.volume.read_current())
        self.assertEqual(registry["profiles"]["acme-web"]["latest"], "1.2.0")

    def test_incompatible_core_range(self):
        author = self.case.invite()[1]
        from helpers import fictional_profile_files
        files = fictional_profile_files("acme-old", "1.0.0")
        meta = json.loads(files["profile.json"])
        meta["compatibleCore"] = ">=9.9.9 <10.0.0"
        files["profile.json"] = json.dumps(meta, ensure_ascii=False).encode("utf-8")
        blob = contract.archive(files)
        with self.assertRaises(ValidationFailed):
            self.engine.publish(author, blob)


class IdempotencyTest(Base):
    def test_retry_replays_response(self):
        author = self.case.invite()[1]
        blob = profile_zip(self.engine, "acme-idem", "1.0.0")
        req_hash = digest(blob)
        first = self.engine.publish(author, blob, idem_key="k1", request_hash=req_hash)
        second = self.engine.publish(author, blob, idem_key="k1", request_hash=req_hash)
        self.assertEqual(first, second)
        self.assertEqual(self.engine.volume.read_current(), "000002")

    def test_same_key_different_content_conflicts(self):
        author = self.case.invite()[1]
        blob = profile_zip(self.engine, "acme-idem2", "1.0.0")
        self.engine.publish(author, blob, idem_key="k2", request_hash=digest(blob))
        other = profile_zip(self.engine, "acme-idem2b", "1.0.0")
        with self.assertRaises(IdempotencyConflict):
            self.engine.publish(author, other, idem_key="k2", request_hash=digest(other))

    def test_key_requires_content_hash(self):
        author = self.case.invite()[1]
        blob = profile_zip(self.engine, "acme-idem3", "1.0.0")
        with self.assertRaises(ValidationFailed):
            self.engine.publish(author, blob, idem_key="k3")


class LifecycleTest(Base):
    def test_deprecate_activate(self):
        author = self.case.invite()[1]
        self.case.publish(author, "acme-life", "1.0.0")
        self.engine.deprecate(author, "acme-life")
        registry = self.engine.volume.read_registry(self.engine.volume.read_current())
        self.assertEqual(registry["profiles"]["acme-life"]["status"], "deprecated")
        # still installable data-wise: versions intact
        self.assertIn("1.0.0", registry["profiles"]["acme-life"]["versions"])
        self.engine.activate(author, "acme-life")
        registry = self.engine.volume.read_registry(self.engine.volume.read_current())
        self.assertNotIn("status", registry["profiles"]["acme-life"])
        with self.assertRaises(StateConflict):
            self.engine.activate(author, "acme-life")

    def test_delete_semantics(self):
        owner = self.case.invite()[1]
        self.case.publish(owner, "acme-gone", "1.0.0")
        blob = profile_zip(self.engine, "acme-gone", "1.1.0", name="ACME 消失")
        self.engine.publish_version(owner, "acme-gone", "1.1.0", blob)
        collab_account, _ = self.case.invite("协作者")
        _, collab_plain = self.engine.issue_token(owner, collab_account, namespace="acme-gone")
        collab = self.engine.authenticate(collab_plain)
        with self.assertRaises(ValidationFailed):
            self.engine.delete(owner, "acme-gone")
        self.engine.delete(owner, "acme-gone", confirm=True)
        current = self.engine.volume.read_current()
        registry = self.engine.volume.read_registry(current)
        self.assertNotIn("acme-gone", registry["profiles"])
        manifest = self.engine.volume.read_manifest(current)
        self.assertFalse(any(k.startswith("profiles/acme-gone/") for k in manifest["packages"]))
        # collaborator token revoked; namespace reserved; gone for further ops
        with self.assertRaises(Unauthorized):
            self.engine.authenticate(collab_plain)
        with self.assertRaises(Gone):
            self.engine.delete(owner, "acme-gone", confirm=True)
        with self.assertRaises(Gone):
            blob = profile_zip(self.engine, "acme-gone", "1.2.0")
            self.engine.publish_version(owner, "acme-gone", "1.2.0", blob)
        # ID cannot be republished even by the owner
        with self.assertRaises(Conflict):
            self.case.publish(owner, "acme-gone", "2.0.0")
        # private bytes retained
        retained = self.engine.volume.package_path("profiles", "acme-gone", "1.0.0",
                                                   "acme-gone-1.0.0.zip")
        self.assertTrue(retained.is_file())

    def test_delete_retires_replacement(self):
        admin = self.case.admin
        owner = self.case.invite()[1]
        self.case.publish(owner, "acme-new", "1.0.0")
        with self.engine.session() as (conn, store):
            store.set_site_state(
                "replacements",
                {"acme-old": {"replacement": "acme-new", "reason": "改名"}})
            conn.commit()
        self.engine.delete(owner, "acme-new", confirm=True)
        registry = self.engine.volume.read_registry(self.engine.volume.read_current())
        self.assertNotIn("replacements", registry)
        with self.engine.session() as (_, store):
            retired = store.get_site_state("replacements_retired")
        self.assertEqual(retired["acme-old"]["replacement"], "acme-new")

    def test_metadata_update(self):
        author = self.case.invite()[1]
        self.case.publish(author, "acme-meta", "1.0.0", name="旧名称")
        blob = profile_zip(self.engine, "acme-meta", "1.1.0", name="旧名称")
        self.engine.publish_version(author, "acme-meta", "1.1.0", blob)
        self.engine.update_metadata(author, "acme-meta", display_name="新名称",
                                    description="简介", tags=["示例", "测试"])
        registry = self.engine.volume.read_registry(self.engine.volume.read_current())
        for entry in registry["profiles"]["acme-meta"]["versions"].values():
            self.assertEqual(entry["name"], "新名称")
        with self.engine.session() as (_, store):
            ns = store.get_namespace("acme-meta")
        self.assertEqual(json.loads(ns["tags"]), ["示例", "测试"])
        with self.assertRaises(ValidationFailed):
            self.engine.update_metadata(author, "acme-meta", display_name="  ")


class CoreUpgradeTest(Base):
    def test_reject_incomplete_core_before_switch(self):
        import io
        import warnings
        from zipfile import ZipFile
        with ZipFile(io.BytesIO(fictional_core_zip("1.1.0"))) as archive:
            original = {name: archive.read(name) for name in archive.namelist()}
        prefix = "api-contract-kit/"
        previous = self.engine.volume.read_current()
        for fault in ("missing", "duplicate", "unlisted", "version", "path"):
            with self.subTest(fault=fault):
                files = dict(original)
                manifest = json.loads(files[prefix + "manifest.json"])
                if fault == "missing":
                    del files[prefix + "SKILL.md"]
                    del manifest["files"]["SKILL.md"]
                if fault == "unlisted":
                    files[prefix + "extra.md"] = b"extra"
                if fault == "version":
                    files[prefix + "VERSION"] = b"1.2.0"
                    manifest["files"]["VERSION"] = digest(b"1.2.0")
                if fault == "path":
                    files[prefix + "docs\\extra.md"] = b"extra"
                    manifest["files"]["docs\\extra.md"] = digest(b"extra")
                files[prefix + "manifest.json"] = json.dumps(manifest).encode()
                stream = io.BytesIO()
                with ZipFile(stream, "w") as archive:
                    for name, data in files.items():
                        archive.writestr(name, data)
                    if fault == "duplicate":
                        with warnings.catch_warnings():
                            warnings.simplefilter("ignore", UserWarning)
                            archive.writestr(prefix + "SKILL.md", files[prefix + "SKILL.md"])
                with self.assertRaises(ValidationFailed):
                    self.engine.core_upgrade(self.case.admin, stream.getvalue())
                self.assertEqual(self.engine.volume.read_current(), previous)
                self.assertFalse(self.engine.pending_operations())

    def test_same_version_immutable(self):
        with self.assertRaises(Conflict):
            self.engine.core_upgrade(self.case.admin, fictional_core_zip())
        response = self.engine.core_upgrade(self.case.admin, fictional_core_zip("1.1.0"))
        self.assertEqual(response["result"]["core"], "1.1.0")
        registry = self.engine.volume.read_registry(self.engine.volume.read_current())
        self.assertEqual(registry["core"]["latest"], "1.1.0")
        self.assertIn("1.0.0", registry["core"]["versions"])

    def test_invalid_core_zip(self):
        import io
        from zipfile import ZipFile
        stream = io.BytesIO()
        with ZipFile(stream, "w") as z:
            z.writestr("nope.txt", "x")
        with self.assertRaises(ValidationFailed):
            self.engine.core_upgrade(self.case.admin, stream.getvalue())


class ConcurrencyTest(Base):
    def _race(self, thunks):
        results, errors = [], []
        lock = threading.Lock()

        def worker(fn):
            try:
                result = fn()
            except Exception as exc:  # noqa: BLE001 - collected for assertion
                with lock:
                    errors.append(exc)
            else:
                with lock:
                    results.append(result)

        threads = [threading.Thread(target=worker, args=(t,)) for t in thunks]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        return results, errors

    def test_first_publish_wins_id(self):
        authors = [self.case.invite("作者%d" % i)[1] for i in range(4)]
        blob = profile_zip(self.engine, "acme-race", "1.0.0")
        results, errors = self._race(
            [(lambda a=a: lambda: self.engine.publish(a, blob))() for a in authors])
        self.assertEqual(len(results), 1, errors)
        self.assertEqual(len(errors), 3)
        self.assertTrue(all(isinstance(e, Conflict) for e in errors), errors)

    def test_racing_new_versions(self):
        author = self.case.invite()[1]
        self.case.publish(author, "acme-race2", "1.0.0")
        blob = profile_zip(self.engine, "acme-race2", "1.1.0")
        results, errors = self._race(
            [lambda: self.engine.publish_version(author, "acme-race2", "1.1.0", blob)]
            * 4)
        self.assertFalse(errors)
        self.assertEqual(len(results), 4)
        self.assertEqual(sum(bool(r.get("unchanged")) for r in results), 3)
        self.assertEqual(len({r["generation"] for r in results}), 1)
        registry = self.engine.volume.read_registry(self.engine.volume.read_current())
        self.assertEqual(registry["profiles"]["acme-race2"]["latest"], "1.1.0")

    def test_delete_vs_publish_serialized(self):
        owner = self.case.invite()[1]
        self.case.publish(owner, "acme-fight", "1.0.0")
        blob = profile_zip(self.engine, "acme-fight", "1.1.0")
        results, errors = self._race([
            lambda: self.engine.delete(owner, "acme-fight", confirm=True),
            lambda: self.engine.publish_version(owner, "acme-fight", "1.1.0", blob),
        ] * 3)
        # whichever ran first wins; no torn state either way
        current = self.engine.volume.read_current()
        registry = self.engine.volume.read_registry(current)
        deleted = "acme-fight" not in registry["profiles"]
        if deleted:
            self.assertTrue(all(isinstance(e, (Gone, StateConflict)) for e in errors),
                            errors)
        else:
            self.assertEqual(registry["profiles"]["acme-fight"]["latest"], "1.1.0")


class FaultInjectionTest(Base):
    """Crash at every persistence boundary, then recover: the matrix in operations.md."""

    def _publish_with_fault(self, hook_name):
        author = self.case.invite()[1]
        blob = profile_zip(self.engine, "acme-crash", "1.0.0")
        self.engine.hooks[hook_name] = lambda name: (_ for _ in ()).throw(RuntimeError("boom"))
        with self.assertRaises(RuntimeError):
            self.engine.publish(author, blob)
        self.engine.hooks.clear()

    def test_crash_after_snapshot_aborts(self):
        before = self.engine.volume.read_current()
        self._publish_with_fault("after_snapshot")
        self.assertEqual(self.engine.volume.read_current(), before)
        # recovery completes the aborted operation
        self.engine.recover()
        registry = self.engine.volume.read_registry(self.engine.volume.read_current())
        self.assertNotIn("acme-crash", registry["profiles"])
        self.assertFalse(self.engine.pending_operations())

    def test_crash_after_db_intent_aborts(self):
        """P1-1 regression: an aborted commit must leave NO business state that a
        later operation could resurrect, and a following publish must stay clean."""
        before = self.engine.volume.read_current()
        self._publish_with_fault("after_db_intent")
        self.assertEqual(self.engine.volume.read_current(), before)
        with self.engine.session() as (conn, store):
            self.assertIsNone(store.get_namespace("acme-crash"))
        self.engine.recover()
        with self.engine.session() as (conn, _):
            ops = [dict(o) for o in conn.execute(
                "SELECT action, status FROM operations").fetchall()]
        self.assertIn({"action": "publish", "status": "aborted"}, ops)
        # 恢复后继续发布：已 aborted 的内容不得上线
        author = self.case.invite("后来者")[1]
        self.case.publish(author, "acme-later", "1.0.0")
        registry = self.engine.volume.read_registry(self.engine.volume.read_current())
        self.assertIn("acme-later", registry["profiles"])
        self.assertNotIn("acme-crash", registry["profiles"])
        manifest = self.engine.volume.read_manifest(self.engine.volume.read_current())
        self.assertFalse(any("acme-crash" in k for k in manifest["packages"]))

    def test_crash_after_switch_finalizes_with_original_response(self):
        """P1-2 regression: recovery must finalize as done and replay the stored
        response to an idempotent retry (same operation id), not a conflict."""
        author = self.case.invite()[1]
        blob = profile_zip(self.engine, "acme-crash", "1.0.0")
        req_hash = digest(blob)
        self.engine.hooks["after_switch"] = lambda name: (_ for _ in ()).throw(RuntimeError("boom"))
        with self.assertRaises(RuntimeError):
            self.engine.publish(author, blob, idem_key="k-crash", request_hash=req_hash)
        self.engine.hooks.clear()
        generation = self.engine.volume.read_current()
        self.assertEqual(generation, "000002")
        self.engine.recover()
        registry = self.engine.volume.read_registry(generation)
        self.assertIn("acme-crash", registry["profiles"])
        self.assertFalse(self.engine.pending_operations())
        # 重试必须返回原响应
        replay = self.engine.publish(author, blob, idem_key="k-crash", request_hash=req_hash)
        self.assertEqual(replay["generation"], generation)
        self.assertEqual(replay["result"], {"profile": "acme-crash", "version": "1.0.0"})
        self.assertEqual(self.engine.volume.read_current(), generation)

    def test_finalize_database_failure_refuses_then_recovers(self):
        """P1-3: a real database failure after the switch must not report success,
        must block further writes, and recovery must settle the pending commit."""
        import os
        import stat
        author = self.case.invite()[1]
        blob = profile_zip(self.engine, "acme-dbfail", "1.0.0")
        db = self.engine.volume.db_path

        def chmod_db_readonly(name):
            # 真实数据库故障：主库只读。sqlite 的 -wal/-shm 旁车文件会继承
            # 该权限，恢复前必须由运维一并修复（这正是"拒绝写入直到恢复"的语义）。
            os.chmod(str(db), stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)

        self.engine.hooks["after_switch"] = chmod_db_readonly
        try:
            with self.assertRaises(Unavailable):
                self.engine.publish(author, blob)
        finally:
            self.engine.hooks.clear()
            for sidecar in self.engine.volume.path.glob("registry.db*"):
                os.chmod(str(sidecar), stat.S_IRUSR | stat.S_IWUSR
                         | stat.S_IRGRP | stat.S_IROTH)
        # 切换已发生：业务已生效但不允许"失败后被当作没发生"
        registry = self.engine.volume.read_registry(self.engine.volume.read_current())
        self.assertIn("acme-dbfail", registry["profiles"])
        # 恢复补齐落库；此后写入正常
        self.engine.recover()
        self.assertFalse(self.engine.pending_operations())
        blob2 = profile_zip(self.engine, "acme-dbfail", "1.1.0")
        response = self.engine.publish_version(author, "acme-dbfail", "1.1.0", blob2)
        self.assertEqual(response["result"]["version"], "1.1.0")

    def test_pointer_write_failure_aborts_and_volume_stays_usable(self):
        """P1-3: a real pointer-write failure (read-only volume dir) leaves the
        old pointer intact; recovery aborts the candidate; later publishes work."""
        import os
        import stat
        author = self.case.invite()[1]
        blob = profile_zip(self.engine, "acme-ptrfail", "1.0.0")
        vol = self.engine.volume.path

        def chmod_vol_readonly(name):
            os.chmod(str(vol), stat.S_IRUSR | stat.S_IXUSR)

        self.engine.hooks["after_db_intent"] = chmod_vol_readonly
        try:
            with self.assertRaises(Unavailable):
                self.engine.publish(author, blob)
        finally:
            self.engine.hooks.clear()
            os.chmod(str(vol), stat.S_IRWXU | stat.S_IRGRP | stat.S_IXGRP
                     | stat.S_IROTH | stat.S_IXOTH)
        before = self.engine.volume.read_current()
        self.engine.recover()
        self.assertEqual(self.engine.volume.read_current(), before)
        with self.engine.session() as (_, store):
            self.assertIsNone(store.get_namespace("acme-ptrfail"))
        # 后续发布正常，且 aborted 内容不出现
        self.case.publish(author, "acme-after", "1.0.0")
        registry = self.engine.volume.read_registry(self.engine.volume.read_current())
        self.assertIn("acme-after", registry["profiles"])
        self.assertNotIn("acme-ptrfail", registry["profiles"])

    def test_crash_after_finalize_is_silent(self):
        author = self.case.invite()[1]
        blob = profile_zip(self.engine, "acme-ok", "1.0.0")
        self.engine.hooks["after_finalize"] = lambda name: (_ for _ in ()).throw(RuntimeError("boom"))
        # success is already durable at this point: the crash only loses the response
        with self.assertRaises(RuntimeError):
            self.engine.publish(author, blob)
        self.engine.hooks.clear()
        registry = self.engine.volume.read_registry(self.engine.volume.read_current())
        self.assertIn("acme-ok", registry["profiles"])
        self.engine.recover()
        self.assertFalse(self.engine.pending_operations())

    def test_recovery_refuses_inconsistent_pointer(self):
        self.engine.volume.write_current("999999")
        self.engine.close()
        from registryd.engine import Engine
        with self.assertRaises(RecoveryFailed):
            Engine(self.case.volume_path).open()


class BackupTest(Base):
    def test_export_verify_restore(self):
        owner = self.case.invite()[1]
        self.case.publish(owner, "acme-keep", "1.0.0")
        self.engine.delete(owner, "acme-keep", confirm=True)
        dest = Path(self._tmp.name) / "backup"
        manifest = backup.export_backup(self.engine.volume, dest)
        self.assertEqual(manifest["current"], self.engine.volume.read_current())
        verified = backup.verify_export(dest)
        self.assertGreaterEqual(verified["packages"], 2)  # core + deleted profile
        restore_dir = Path(self._tmp.name) / "restored"
        backup.restore_backup(dest, restore_dir)
        from registryd.engine import Engine
        engine = Engine(str(restore_dir)).open()
        try:
            status = engine.status()
            self.assertEqual(status["current"], manifest["current"])
            self.assertEqual(status["profiles"].get("acme-keep"), "deleted")
            registry = engine.volume.read_registry(status["current"])
            self.assertNotIn("acme-keep", registry["profiles"])
        finally:
            engine.close()

    def test_export_refuses_pending(self):
        author = self.case.invite()[1]
        blob = profile_zip(self.engine, "acme-pend", "1.0.0")
        self.engine.hooks["after_switch"] = lambda name: (_ for _ in ()).throw(RuntimeError("boom"))
        with self.assertRaises(RuntimeError):
            self.engine.publish(author, blob)
        self.engine.hooks.clear()
        with self.assertRaises(Unavailable):
            backup.export_backup(self.engine.volume, Path(self._tmp.name) / "backup2")
        self.engine.recover()  # finishes the switched operation
        backup.export_backup(self.engine.volume, Path(self._tmp.name) / "backup3")

    def test_export_requires_empty_dest(self):
        dest = Path(self._tmp.name) / "backup4"
        dest.mkdir()
        (dest / "x").write_text("occupied")
        with self.assertRaises(Unavailable):
            backup.export_backup(self.engine.volume, dest)

    def _exported(self):
        owner = self.case.invite()[1]
        self.case.publish(owner, "acme-bk", "1.0.0")
        dest = Path(self._tmp.name) / "backupx"
        backup.export_backup(self.engine.volume, dest)
        return dest

    def test_verify_detects_corrupted_package(self):
        dest = self._exported()
        target = next((dest / "packages").rglob("*.zip"))
        target.write_bytes(b"broken")
        with self.assertRaises(ValidationFailed):
            backup.verify_export(dest)

    def test_verify_detects_deleted_package(self):
        dest = self._exported()
        next((dest / "packages").rglob("*.zip")).unlink()
        with self.assertRaises(ValidationFailed):
            backup.verify_export(dest)

    def test_verify_detects_modified_snapshot(self):
        dest = self._exported()
        current = (dest / "current").read_text().strip()
        reg = dest / "snapshots" / current / "registry.json"
        reg.write_text(reg.read_text().replace("acme-bk", "acme-evil"))
        with self.assertRaises(ValidationFailed):
            backup.verify_export(dest)

    def test_verify_detects_corrupted_database(self):
        dest = self._exported()
        (dest / "registry.db").write_bytes(b"not a database")
        with self.assertRaises(ValidationFailed):
            backup.verify_export(dest)

    def test_verify_detects_db_snapshot_drift(self):
        dest = self._exported()
        # 删除数据库中的命名空间行：摘要都对，但 DB 与快照逻辑不一致
        import sqlite3
        conn = sqlite3.connect(str(dest / "registry.db"))
        try:
            conn.execute("DELETE FROM versions")
            conn.execute("DELETE FROM namespaces")
            conn.commit()
        finally:
            conn.close()
        with self.assertRaises(ValidationFailed):
            backup.verify_export(dest)

    def test_verify_detects_cleared_package_map_with_recomputed_manifest(self):
        """P1-5: Codex repro -- clear the snapshot's package map, recompute the
        outer digest list (self digest does not cover it): verification must
        still fail on internal correspondence."""
        dest = self._exported()
        current = (dest / "current").read_text().strip()
        manifest_path = dest / "snapshots" / current / "manifest.json"
        manifest = json.loads(manifest_path.read_text())
        manifest["packages"] = {}
        manifest_path.write_text(json.dumps(manifest, indent=2))
        # 攻击者重算外层清单（self 只覆盖 format/exportedAt/current，不受影响）
        import json as _json
        outer = _json.loads((dest / "backup.json").read_text())
        outer["files"] = backup._tree_digests(dest)
        (dest / "backup.json").write_text(_json.dumps(outer, indent=2))
        with self.assertRaises(EngineError):
            backup.verify_export(dest)

    def test_verify_detects_version_drift_not_visible_in_sets(self):
        """摘要全对但 DB 版本摘要与 registry 不符（集合相同、内容不同）。"""
        import sqlite3
        dest = self._exported()
        conn = sqlite3.connect(str(dest / "registry.db"))
        try:
            conn.execute("UPDATE versions SET sha256=? WHERE version='1.0.0'",
                         ("f" * 64,))
            conn.commit()
        finally:
            conn.close()
        with self.assertRaises(EngineError):
            backup.verify_export(dest)

    def test_empty_volume_backup_roundtrip(self):
        from registryd.volume import Volume
        empty_vol = Volume(str(Path(self._tmp.name) / "vol-empty"))
        Volume.init(empty_vol.path)
        dest = Path(self._tmp.name) / "backup-empty"
        manifest = backup.export_backup(empty_vol, dest)
        self.assertIsNone(manifest["current"])
        verified = backup.verify_export(dest)
        self.assertIsNone(verified["current"])
        restored = Path(self._tmp.name) / "restored-empty"
        backup.restore_backup(dest, restored)
        from registryd.engine import Engine
        engine = Engine(str(restored)).open()
        try:
            self.assertIsNone(engine.volume.read_current())
        finally:
            engine.close()


class TakedownTest(Base):
    def test_admin_takedown_soft_and_hard(self):
        owner = self.case.invite()[1]
        self.case.publish(owner, "acme-td", "1.0.0")
        self.engine.takedown(self.case.admin, "acme-td")
        registry = self.engine.volume.read_registry(self.engine.volume.read_current())
        self.assertEqual(registry["profiles"]["acme-td"].get("status"), "deprecated")
        self.engine.takedown(self.case.admin, "acme-td", hard=True)
        registry = self.engine.volume.read_registry(self.engine.volume.read_current())
        self.assertNotIn("acme-td", registry["profiles"])

    def test_non_admin_takedown_forbidden(self):
        owner = self.case.invite()[1]
        self.case.publish(owner, "acme-td2", "1.0.0")
        with self.assertRaises(Forbidden):
            self.engine.takedown(owner, "acme-td2")


class FirstPublishCrashTest(unittest.TestCase):
    """P1-2: the very first publish on a fresh volume crashing before the switch
    must recover as aborted and allow re-import; after the switch -> done."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        from registryd.volume import Volume
        self.volume_path = str(Path(self._tmp.name) / "vol")
        Volume.init(self.volume_path)
        from helpers import fictional_core_zip
        self.core_blob = fictional_core_zip()
        self.core_hash = digest(self.core_blob)

    def _fresh_admin(self):
        from registryd.engine import Engine
        engine = Engine(self.volume_path).open()
        _, _, plain = engine.bootstrap_admin("管理员")
        return engine, engine.authenticate(plain)

    def test_crash_before_first_switch_recovers_and_reimports(self):
        for hook in ("after_stage", "after_snapshot", "after_db_intent"):
            with self.subTest(hook=hook):
                tmp = Path(tempfile.mkdtemp())
                self._run_one(hook, tmp)

    def _run_one(self, hook, tmp):
        from registryd.engine import Engine
        from registryd.volume import Volume
        volume_path = str(tmp / "vol")
        Volume.init(volume_path)
        engine = Engine(volume_path).open()
        _, _, plain = engine.bootstrap_admin("管理员")
        admin = engine.authenticate(plain)
        engine.hooks[hook] = lambda name: (_ for _ in ()).throw(RuntimeError("boom"))
        try:
            with self.assertRaises(RuntimeError):
                engine.core_upgrade(admin, self.core_blob, idem_key="k1",
                                    request_hash=self.core_hash)
        finally:
            engine.hooks.clear()
            engine.close()
        # 重新开卷：正常（首次未切换属合法状态），pending 已终止
        engine = Engine(volume_path).open()
        try:
            self.assertIsNone(engine.volume.read_current())
            self.assertFalse(engine.pending_operations())
        finally:
            engine.close()
        # 允许重新导入（首次未完成，同版本可再次导入）；孤儿代次只占编号
        engine = Engine(volume_path).open()
        try:
            admin = engine.authenticate(plain)
            response = engine.core_upgrade(admin, self.core_blob, idem_key="k2",
                                           request_hash=self.core_hash)
            self.assertEqual(response["result"]["core"], "1.0.0")
            self.assertIsNotNone(engine.volume.read_current())
            self.assertEqual(engine.status()["coreVersions"], ["1.0.0"])
        finally:
            engine.close()

    def test_crash_after_first_switch_finalizes(self):
        from registryd.engine import Engine
        engine, admin = self._fresh_admin()
        engine.hooks["after_switch"] = lambda name: (_ for _ in ()).throw(RuntimeError("boom"))
        try:
            with self.assertRaises(RuntimeError):
                engine.core_upgrade(admin, self.core_blob, idem_key="k1",
                                    request_hash=self.core_hash)
        finally:
            engine.hooks.clear()
            engine.close()
        engine = Engine(self.volume_path).open()
        try:
            status = engine.status()
            self.assertEqual(status["current"], "000001")
            self.assertEqual(status["coreVersions"], ["1.0.0"])
            self.assertFalse(engine.pending_operations())
        finally:
            engine.close()


class IdempotencyReplayTest(Base):
    """P1-3: response-lost retries for every write op return the original
    response (same operation id); conflicts are still enforced."""

    def test_publish_version_retry_returns_original(self):
        author = self.case.invite()[1]
        self.case.publish(author, "acme-r1", "1.0.0")
        blob = profile_zip(self.engine, "acme-r1", "1.1.0")
        h = digest(blob)
        first = self.engine.publish_version(author, "acme-r1", "1.1.0", blob,
                                            idem_key="pv1", request_hash=h)
        retry = self.engine.publish_version(author, "acme-r1", "1.1.0", blob,
                                            idem_key="pv1", request_hash=h)
        self.assertEqual(first, retry)
        with self.assertRaises(IdempotencyConflict):
            self.engine.publish_version(author, "acme-r1", "1.1.0", blob,
                                        idem_key="pv1", request_hash=digest(b"other"))

    def test_deprecate_activate_retry_returns_original(self):
        author = self.case.invite()[1]
        self.case.publish(author, "acme-r2", "1.0.0")
        first = self.engine.deprecate(author, "acme-r2", idem_key="d1",
                                      request_hash=digest(b"d"))
        retry = self.engine.deprecate(author, "acme-r2", idem_key="d1",
                                      request_hash=digest(b"d"))
        self.assertEqual(first["operation"], retry["operation"])
        # 不同键重试按状态机冲突处理
        with self.assertRaises(StateConflict):
            self.engine.deprecate(author, "acme-r2")
        second = self.engine.activate(author, "acme-r2", idem_key="a1",
                                      request_hash=digest(b"a"))
        retry2 = self.engine.activate(author, "acme-r2", idem_key="a1",
                                      request_hash=digest(b"a"))
        self.assertEqual(second["operation"], retry2["operation"])

    def test_delete_retry_returns_original_not_gone(self):
        author = self.case.invite()[1]
        self.case.publish(author, "acme-r3", "1.0.0")
        first = self.engine.delete(author, "acme-r3", confirm=True, idem_key="x1",
                                   request_hash=digest(b"x"))
        retry = self.engine.delete(author, "acme-r3", confirm=True, idem_key="x1",
                                   request_hash=digest(b"x"))
        self.assertEqual(first["operation"], retry["operation"])
        with self.assertRaises(Conflict):
            self.engine.delete(author, "acme-r3", confirm=True, idem_key="x1",
                               request_hash=digest(b"forged"))

    def test_core_upgrade_retry_returns_original(self):
        from helpers import fictional_core_zip
        blob = fictional_core_zip("1.1.0")
        first = self.engine.core_upgrade(self.case.admin, blob, idem_key="c1",
                                         request_hash=digest(blob))
        retry = self.engine.core_upgrade(self.case.admin, blob, idem_key="c1",
                                         request_hash=digest(blob))
        self.assertEqual(first["operation"], retry["operation"])
        self.assertEqual(self.engine.volume.read_current(), first["generation"])


class StartupIntegrityTest(Base):
    """P1-4: startup refuses corrupted or contradictory committed state."""

    def _reopen(self):
        from registryd.engine import Engine
        self.engine.close()
        return Engine(self.case.volume_path)

    def test_corrupted_registry_refuses_open(self):
        current = self.engine.volume.read_current()
        reg = self.engine.volume.snapshot_dir(current) / "registry.json"
        reg.write_bytes(b"garbage")
        with self.assertRaises(RecoveryFailed):
            self._reopen().open()

    def test_missing_package_refuses_open(self):
        target = next((self.engine.volume.packages / "core").rglob("*.zip"))
        target.unlink()
        with self.assertRaises(RecoveryFailed):
            self._reopen().open()

    def test_manifest_digest_mismatch_refuses_open(self):
        current = self.engine.volume.read_current()
        snap = self.engine.volume.snapshot_dir(current)
        import json
        manifest = json.loads((snap / "manifest.json").read_text())
        manifest["packages"] = {"core/1.0.0/api-contract-kit-1.0.0.zip": "0" * 64}
        (snap / "manifest.json").write_text(json.dumps(manifest, indent=2))
        with self.assertRaises(RecoveryFailed):
            self._reopen().open()

    def test_committed_generation_mismatch_refuses_open(self):
        with self.engine.session() as (conn, store):
            store.set_site_state("committed_generation", "000099")
            conn.commit()
        with self.assertRaises(RecoveryFailed):
            self._reopen().open()

    def test_lost_pointer_with_committed_generation_refuses_open(self):
        with self.engine.session() as (conn, store):
            committed = store.get_site_state("committed_generation")
            self.assertIsNotNone(committed)
        self.engine.volume.current_path.write_bytes(b"")
        with self.assertRaises(RecoveryFailed):
            self._reopen().open()

    def test_legacy_volume_backfills_committed_generation(self):
        with self.engine.session() as (conn, store):
            conn.execute("DELETE FROM site_state WHERE key='committed_generation'")
            conn.commit()
        engine = self._reopen().open()
        try:
            self.assertEqual(engine.volume.read_current(), "000001")
            with engine.session() as (_, store):
                self.assertEqual(store.get_site_state("committed_generation"), "000001")
        finally:
            engine.close()


class PublishStandardTest(Base):
    """P1-7: eight base files for new publishes; same-version content rules."""

    def _zip_missing(self, pid, version, drop):
        from helpers import fictional_profile_files
        files = fictional_profile_files(pid, version)
        del files[drop]
        return contract.archive(files)

    def test_publish_requires_eight_base_files(self):
        author = self.case.invite()[1]
        for drop in ("evidence.md", "consumer.md", "CHANGELOG.md"):
            blob = self._zip_missing("acme-" + drop.replace(".", "-"), "1.0.0", drop)
            with self.assertRaises(ValidationFailed):
                self.engine.publish(author, blob)

    def test_publish_version_requires_eight_base_files(self):
        author = self.case.invite()[1]
        self.case.publish(author, "acme-full", "1.0.0")
        blob = self._zip_missing("acme-full", "1.1.0", "maintenance.md")
        with self.assertRaises(ValidationFailed):
            self.engine.publish_version(author, "acme-full", "1.1.0", blob)

    def test_same_version_same_content_is_idempotent_success(self):
        author = self.case.invite()[1]
        blob = profile_zip(self.engine, "acme-idemv", "1.0.0")
        self.case.publish(author, "acme-idemv", "1.0.0")
        before_gen = self.engine.volume.read_current()
        response = self.engine.publish_version(author, "acme-idemv", "1.0.0", blob)
        self.assertTrue(response["unchanged"])
        self.assertEqual(response["generation"], before_gen)
        self.assertEqual(self.engine.volume.read_current(), before_gen)

    def test_unchanged_binds_key_and_replays_original_generation(self):
        author = self.case.invite()[1]
        pid = "acme-repeat"
        self.case.publish(author, pid, "1.0.0")
        blob = profile_zip(self.engine, pid, "1.0.0")
        args = (author, pid, "1.0.0", blob, "repeat", digest(blob))
        response = self.engine.publish_version(*args)
        self.assertTrue(response["unchanged"])
        self.engine.deprecate(author, pid)
        self.assertEqual(self.engine.publish_version(*args), response)
        other = profile_zip(self.engine, pid, "1.1.0")
        with self.assertRaises(IdempotencyConflict):
            self.engine.publish_version(author, pid, "1.1.0", other, "repeat", digest(other))

    def test_expired_key_reuse_preserves_operation_history(self):
        author = self.case.invite()[1]
        first = self.case.publish(author, "first", "1.0.0", idem_key="key", request_hash="a")
        with self.engine.session() as (conn, store):
            conn.execute("UPDATE operations SET finished_at=datetime('now','-29 days') WHERE id=?",
                         (first["operation"],))
            conn.commit()
        with self.assertRaises(IdempotencyConflict):
            self.case.publish(author, "second", "1.0.0", idem_key="key", request_hash="b")
        with self.engine.session() as (conn, store):
            conn.execute("UPDATE operations SET finished_at=datetime('now','-30 days') WHERE id=?",
                         (first["operation"],))
            conn.commit()
        second = self.case.publish(author, "second", "1.0.0", idem_key="key", request_hash="b")
        self.assertNotEqual(first["operation"], second["operation"])
        self.assertEqual(self.engine.get_operation(author, first["operation"])["response"], first)
        self.assertEqual(self.case.publish(author, "second", "1.0.0", idem_key="key",
                                           request_hash="b"), second)

    def test_same_version_different_content_conflicts(self):
        author = self.case.invite()[1]
        self.case.publish(author, "acme-diffv", "1.0.0")
        blob = profile_zip(self.engine, "acme-diffv", "1.0.0", changes=["篡改内容"])
        with self.assertRaises(Conflict):
            self.engine.publish_version(author, "acme-diffv", "1.0.0", blob)
        # 原版本内容未被覆盖
        registry = self.engine.volume.read_registry(self.engine.volume.read_current())
        entry = registry["profiles"]["acme-diffv"]["versions"]["1.0.0"]
        self.assertEqual(entry["changes"], ["初始版本"])


class EntryTest(Base):
    def test_replay_and_unchanged_require_live_token(self):
        for frozen in (False, True):
            owner = self.case.invite()[1]
            pid = "sample-frozen" if frozen else "sample-revoked"
            blob = profile_zip(self.engine, pid, "1.0.0")
            self.engine.publish(owner, blob, "key", digest(blob))
            if frozen:
                self.engine.set_account_status(self.case.admin, owner.account_id, "frozen")
            else:
                self.engine.revoke_token(self.case.admin, owner.token_id)
            with self.assertRaises((Forbidden, Unauthorized)):
                self.engine.publish(owner, blob, "key", digest(blob))
            with self.assertRaises((Forbidden, Unauthorized)):
                self.engine.publish_version(owner, pid, "1.0.0", blob)

    def test_corrupt_volume_blocks_permission_writes(self):
        owner = self.case.invite()[1]
        vol = self.engine.volume
        (vol.snapshot_dir(vol.read_current()) / "registry.json").write_bytes(b"bad")
        for action in (lambda: self.case.invite(),
                       lambda: self.engine.issue_token(self.case.admin, owner.account_id),
                       lambda: self.engine.revoke_token(self.case.admin, owner.token_id)):
            with self.assertRaises(RecoveryFailed):
                action()

    def test_open_during_publish(self):
        from registryd.engine import Engine
        from concurrent.futures import ThreadPoolExecutor
        owner = self.case.invite()[1]
        with ThreadPoolExecutor(2) as pool:
            opening = pool.submit(Engine(self.case.volume_path).open)
            self.case.publish(owner, "sample-concurrent", "1.0.0")
            self.assertEqual(opening.result().status()["profiles"]["sample-concurrent"], "active")


if __name__ == "__main__":
    unittest.main()
