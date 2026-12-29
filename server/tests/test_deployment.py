"""Deployment and migration checks use temporary volumes and fictional identities."""
import argparse
import json
import sqlite3
from pathlib import Path
import sys
import tempfile
from threading import Thread
import unittest
from unittest.mock import patch

from helpers import VolumeCase, fictional_core_zip, frontend, profile_zip
from registryd import backup, db, inspection
from registryd.engine import Engine
from registryd.errors import Gone, RecoveryFailed, Unauthorized, Unavailable, ValidationFailed
from registryd.http import Server
from registryd.util import digest, dumps, persist_json
from registryd import catalog

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import render_proxy
import verify_origin


class DeploymentTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.case = VolumeCase(tmp.name)
        self.addCleanup(self.case.cleanup)
        self.engine = self.case.engine
        self.path = Path(self.case.volume_path)
        self.admin = self.case.admin

    def inspect(self, **kwargs):
        return inspection.inspect_volume(self.path, **kwargs)

    def files(self):
        return {p.relative_to(self.path): digest(p.read_bytes()) for p in self.path.rglob("*") if p.is_file()}

    def test_inspection_is_read_only_and_distinguishes_steps(self):
        empty = self.root / "empty"
        empty.mkdir()
        self.assertEqual(inspection.inspect_volume(empty)["next"], "init")
        self.assertEqual(list(empty.iterdir()), [])
        before = self.files()
        result = self.inspect(core=fictional_core_zip("1.1.0"))
        self.assertEqual(result["next"], "core-upgrade")
        self.assertEqual(self.inspect(core=self.case.core_blob)["next"], "ready")
        self.assertEqual(self.files(), before)
        self.assertNotIn(self.case.admin_plain, str(result))
        self.assertNotIn(self.admin.account_id, str(result))
        with self.assertRaises(RecoveryFailed):
            self.inspect(owners={"sample": "absent"})

    def test_inspection_does_not_recover_pending_operation(self):
        def crash(_):
            raise RuntimeError("interrupted")
        self.engine.hooks["after_switch"] = crash
        with self.assertRaises(RuntimeError):
            self.case.publish(self.admin, "sample", "1.0.0")
        before = self.files()
        self.assertEqual(self.inspect()["next"], "recover")
        self.assertEqual(self.files(), before)
        self.assertEqual(len(self.engine.pending_operations()), 1)
        self.engine.recover()
        self.assertEqual(self.inspect()["next"], "ready")

    def test_permission_fingerprint_excludes_last_use_but_tracks_revocation(self):
        _, plain = self.engine.create_account(self.admin, "虚构作者")
        initial = self.inspect()
        actor = self.engine.authenticate(plain)
        self.assertEqual(self.inspect(), initial)
        self.engine.revoke_token(self.admin, actor.token_id)
        updated = self.inspect()
        self.assertEqual(updated["current"], initial["current"])
        self.assertNotEqual(updated["permissionsSha256"], initial["permissionsSha256"])
        self.assertEqual(updated["revokedTokens"], 1)

    def test_restore_rejects_wrong_manifest_without_creating_target(self):
        source = self.root / "transfer"
        dest = self.root / "target"
        backup.export_backup(self.engine.volume, source)
        with self.assertRaises(ValidationFailed):
            backup.restore_backup(source, dest, "0" * 64)
        self.assertFalse(dest.exists())
        (source / "current").write_text("other")
        with self.assertRaises(ValidationFailed):
            backup.restore_backup(source, dest)
        self.assertFalse(dest.exists())

    def test_handoff_and_reverse_migration(self):
        owner = self.case.invite()[1]
        self.case.publish(owner, "sample", "1.0.0")
        self.engine.publish_version(owner, "sample", "1.1.0", profile_zip(self.engine, "sample", "1.1.0"))
        self.engine.withdraw_version(self.admin, "sample", "1.0.0")
        _, lost = self.engine.issue_token(self.admin, owner.account_id)
        self.engine.revoke_token(self.admin, self.engine.authenticate(lost).token_id)
        self.engine.set_writes_paused(self.admin, True)
        source = self.inspect()
        transfer = self.root / "transfer"
        manifest = backup.export_backup(self.engine.volume, transfer)
        dest = self.root / "target"
        backup.restore_backup(transfer, dest, manifest["manifestSha256"])
        target = Engine(dest).open()
        self.assertEqual(inspection.inspect_volume(dest), source)
        self.assertTrue(source["writesPaused"])
        with self.assertRaises(Unauthorized):
            target.authenticate(lost)
        with self.assertRaises(Gone):
            catalog.package_files(target.volume, target.volume.snapshot_dir(source["current"]), "sample", "1.0.0")
        for service in (Engine(self.path).open(), target):
            with self.assertRaises(Unavailable):
                service.create_account(self.admin, "停写期间")
            with self.assertRaises(Unavailable):
                service.publish_version(owner, "sample", "1.2.0", profile_zip(service, "sample", "1.2.0"))
        target.set_writes_paused(target.authenticate(self.case.admin_plain), False)
        target.publish_version(owner, "sample", "1.2.0", profile_zip(target, "sample", "1.2.0"))
        self.assertTrue(self.inspect()["writesPaused"])
        target.set_writes_paused(self.admin, True)
        reverse = self.root / "reverse"
        backup.export_backup(target.volume, reverse)
        rollback = self.root / "new-source"
        backup.restore_backup(reverse, rollback)
        self.assertEqual(inspection.inspect_volume(rollback), inspection.inspect_volume(dest))
        self.assertNotEqual(inspection.inspect_volume(rollback)["current"], source["current"])

    def test_restore_defaults_to_paused_even_for_older_exports(self):
        source = self.root / "transfer"
        backup.export_backup(self.engine.volume, source)
        dest = self.root / "target"
        backup.restore_backup(source, dest)
        self.assertTrue(inspection.inspect_volume(dest)["writesPaused"])
        with self.assertRaises(Unavailable):
            Engine(dest).open().create_account(self.admin, "意外写入")

    def test_inspection_accepts_promoted_owner_but_rejects_frozen_account(self):
        account, owner = self.case.invite("作者")
        self.case.publish(owner, "sample", "1.0.0")
        owners = {"sample": account}
        self.engine.set_role(self.admin, account, "admin")
        self.assertEqual(self.inspect(owners=owners)["next"], "ready")
        with self.assertRaises(RecoveryFailed):
            self.inspect(owners={"sample": self.admin.account_id})
        self.engine.set_account_status(self.admin, account, "frozen")
        with self.assertRaises(RecoveryFailed):
            self.inspect(owners=owners)

    def test_v3_migration_interrupted_before_version_registration(self):
        with self.engine.session() as (conn, _):
            conn.execute("DROP TABLE profile_access")
            conn.execute("DELETE FROM schema_migrations WHERE version=4")
            conn.commit()
        connect = db.connect

        def interrupt_before_registration(path):
            conn = connect(path)

            def authorize(action, table, *_):
                if action == sqlite3.SQLITE_INSERT and table == "schema_migrations":
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK

            conn.set_authorizer(authorize)
            return conn

        with patch.object(db, "connect", side_effect=interrupt_before_registration):
            with self.assertRaises(sqlite3.DatabaseError):
                self.engine.open()
        with self.engine.session() as (conn, _):
            self.assertIsNone(conn.execute(
                "SELECT name FROM sqlite_master WHERE name='profile_access'").fetchone())
        self.assertEqual(self.inspect()["schema"], 3)
        self.engine.open()
        self.assertEqual(self.inspect()["schema"], 4)
        self.case.publish(self.admin, "sample", "1.0.0")
        account, _ = self.case.invite()
        self.engine.set_access(self.admin, "sample", account, True)
        self.assertEqual(self.inspect()["activeGrants"], 1)

    def test_v3_upgrade_resumes_previously_created_empty_permissions_table(self):
        with self.engine.session() as (conn, _):
            conn.execute("DELETE FROM schema_migrations WHERE version=4")
            conn.commit()
        self.assertEqual(self.inspect()["next"], "upgrade")
        self.engine.open()
        self.assertEqual(self.inspect()["schema"], 4)
        self.assertEqual(self.inspect()["next"], "ready")

    def test_v3_upgrade_preserves_legacy_scope_and_grants_survive_restore(self):
        owner = self.case.invite("作者")[1]
        account, maintainer = self.case.invite("维护者")
        self.case.publish(owner, "sample", "1.0.0")
        _, scoped = self.engine.issue_token(owner, account, namespace="sample")
        with self.engine.session() as (conn, _):
            conn.execute("DROP TABLE profile_access")
            conn.execute("DELETE FROM schema_migrations WHERE version=4")
            conn.commit()
        before = self.files()
        prior = self.inspect()
        self.assertEqual(prior["schema"], 3)
        self.assertEqual(prior["next"], "upgrade")
        self.assertEqual(self.files(), before)
        self.engine.open()
        self.assertEqual(self.inspect()["schema"], 4)
        self.assertEqual(self.inspect()["permissionsSha256"], prior["permissionsSha256"])
        self.assertEqual(self.engine.authenticate(scoped).namespace, "sample")
        self.assertEqual(self.engine.identity(maintainer)["maintained"], [])
        self.engine.set_access(owner, "sample", account, True, convert_legacy=True)
        transfer, dest = self.root / "export", self.root / "restored"
        backup.export_backup(self.engine.volume, transfer)
        backup.restore_backup(transfer, dest)
        self.assertEqual(self.inspect()["permissionsSha256"], inspection.inspect_volume(dest)["permissionsSha256"])
        restored = Engine(dest).open()
        self.assertEqual(restored.identity(maintainer)["maintained"], ["sample"])
        with self.assertRaises(Unauthorized):
            restored.authenticate(scoped)

    def test_upgrade_interrupted_at_switch_reuses_identity(self):
        volume = self.engine.volume
        current = volume.read_current()
        snapshot = volume.snapshot_dir(current)
        manifest = volume.read_manifest(current)
        for name in ("registry", "catalog"):
            file = snapshot / (name + ".json")
            document = json.loads(file.read_bytes())
            del document["siteId"]
            file.write_bytes(dumps(document))
            manifest[name + "Sha256"] = digest(file.read_bytes())
        sums = snapshot / "SHA256SUMS"
        entries = {**manifest["packages"], "registry.json": manifest["registrySha256"]}
        sums.write_bytes("".join(f"{entries[k]}  {k}\n" for k in sorted(entries)).encode())
        manifest["sumsSha256"] = digest(sums.read_bytes())
        persist_json(snapshot / "manifest.json", manifest)
        persist_json(self.path / "VOLUME_FORMAT", {"format": 1})
        before = self.files()
        self.assertEqual(self.inspect()["volumeFormat"], 1)
        self.assertEqual(self.inspect()["next"], "upgrade")
        self.assertEqual(self.files(), before)
        self.engine.hooks["after_switch"] = lambda _: self.fail("interrupt")
        with self.assertRaises(AssertionError):
            self.engine.open()
        marker = volume.format_info()
        self.assertEqual(marker["format"], 2)
        self.assertEqual(self.inspect()["next"], "recover")
        self.assertNotEqual(volume.read_current(), current)
        reopened = Engine(self.path).open()
        self.assertEqual(reopened.identity(self.admin)["siteId"], marker["siteId"])
        self.assertEqual(self.inspect()["pendingOperations"], 0)
        self.assertNotIn("previousSiteId", volume.format_info())
        self.assertEqual(Engine(self.path).open().volume.read_current(), volume.read_current())

    def test_fork_revokes_copied_credentials_and_preserves_source(self):
        transfer = self.root / "export"
        manifest = backup.export_backup(self.engine.volume, transfer)
        dest = self.root / "fork"
        before = self.inspect()
        with self.assertRaises(ValidationFailed):
            backup.restore_backup(transfer, dest, fork_admin=self.admin.account_id)
        with self.assertRaises(ValidationFailed):
            backup.restore_backup(transfer, dest, manifest["manifestSha256"], fork_admin="absent")
        self.assertFalse(dest.exists())
        result = backup.restore_backup(transfer, dest, manifest["manifestSha256"],
                                       fork_admin=self.admin.account_id)
        target = Engine(dest).open()
        self.assertTrue(result["writesPaused"])
        self.assertNotEqual(result["siteId"], before["siteId"])
        self.assertEqual(result["siteId"], target.volume.read_registry(result["current"])["siteId"])
        with self.assertRaises(Unauthorized):
            target.authenticate(self.case.admin_plain)
        self.assertTrue(target.authenticate(result["token"]).is_admin)
        self.assertEqual(before, self.inspect())

    def test_volume_identity_mismatch_refuses_startup(self):
        marker = self.engine.volume.format_info()
        marker["siteId"] = "0" * 32
        persist_json(self.path / "VOLUME_FORMAT", marker)
        with self.assertRaises(RecoveryFailed):
            Engine(self.path).open()

    def test_proxy_flags_are_independent(self):
        options = dict(prefix="/mirror/", domain="registry.example.test", ip="192.0.2.42",
                       network="192.0.2.0/24", project="demo")
        default = render_proxy.render(**options)
        self.assertNotIn("demo-registry", default)
        self.assertNotIn("api/v1/me", default)
        self.assertIn("api/v1/me", render_proxy.render(**options, admin=True))
        self.assertIn("api/v1/me", render_proxy.render(**options, author=True))
        self.assertIn("demo-site-1:8081", default)
        self.assertIn("api/v1/admin/", render_proxy.render(**options, admin=True))
        self.assertNotIn("api/v1/profiles", render_proxy.render(**options, admin=True))
        self.assertNotIn("api/v1/admin/", render_proxy.render(**options, author=True))
        for field, value in (("network", "0.0.0.0/0"), ("project", "invalid;"), ("prefix", "/../")):
            with self.assertRaises(ValueError):
                render_proxy.render(**{**options, field: value})

    def test_origin_rejects_invalid_input_before_download(self):
        for value in ("https://" + "user@example.test/registry.json", "https://example.test/../registry.json",
                      "http://example.test/registry.json", "https://example.test/registry.json?key=test"):
            with self.assertRaises(ValueError):
                verify_origin.origin(value, False)
        self.assertEqual(verify_origin.origin("http://example.test/registry.json", True), "http://example.test/")

    @unittest.skipUnless(frontend(), "需要站点构建")
    def test_origin_matches_independent_zip_and_rejects_drift(self):
        self.case.publish(self.admin, "sample", "1.0.0")
        core, profile = self.root / "core.zip", self.root / "profile.zip"
        core.write_bytes(self.case.core_blob)
        profile.write_bytes(profile_zip(self.engine, "sample", "1.0.0"))
        args = argparse.Namespace(record=None, core_zip=[core], profile_zip=[profile])
        expected = verify_origin.trusted_packages(args)
        server = Server(("127.0.0.1", 0), self.engine, "/mirror/", frontend=frontend())
        self.addCleanup(server.server_close)
        thread = Thread(target=server.serve_forever, args=(0.02,))
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_port}/mirror/"
        assets = verify_origin.frontend_files(ROOT / "site/dist")
        result = verify_origin.verify(base, expected, frontend=assets)
        self.assertEqual((result["packages"], result["pages"]), (2, 4))
        with self.assertRaisesRegex(ValueError, "独立可信材料"):
            verify_origin.verify(base, {**expected, "extra": "0"})
        with self.assertRaisesRegex(ValueError, "前端资源"):
            verify_origin.verify(base, expected, frontend={**assets, "geist-license.txt": "0"})
        original = verify_origin.read

        def changed(root, path, *args, **kwargs):
            data = original(root, path, *args, **kwargs)
            return data + b"x" if path.endswith(".zip") else data

        with patch.object(verify_origin, "read", changed), self.assertRaisesRegex(ValueError, "下载包摘要"):
            verify_origin.verify(base, expected)
        retired = ["profiles/sample/1.0.0/sample-1.0.0.zip"]
        self.engine.withdraw_version(self.admin, "sample", "1.0.0")
        self.assertEqual(verify_origin.verify(base, expected, retired=retired)["retiredChecked"], 1)
