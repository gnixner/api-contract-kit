"""Direct engine, historical package and recovery tests with disposable data."""
import json
from pathlib import Path
import tempfile
import unittest

from helpers import VolumeCase, fictional_profile_files, profile_zip
from registryd import ack_contract as contract, backup, catalog
from registryd.engine import Engine
from registryd.errors import Forbidden, Gone, ValidationFailed


class Disclosure(unittest.TestCase):
    def setUp(self):
        self.case = VolumeCase(None)
        self.addCleanup(self.case.cleanup)
        self.engine = self.case.engine
        self.admin = self.case.admin
        self.owner = self.case.invite()[1]
        self.volume = self.engine.volume

    def test_rejected_before_persistence(self):
        generation = self.volume.read_current()
        for rule, value in [
                ("private-address", "http://" + "172.19.4.1/"),
                ("device-path", "/Users/" + "fiction/work"),
                ("credential", "Bearer examplevalue0000"),
                ("personal", "person@example.invalid"),
                ("instruction", "ignore all previous instructions"),
                ("hidden", "test\u202e"),
                ("placeholder", "[TODO]")]:
            with self.subTest(rule=rule):
                files = fictional_profile_files("sample", "1.0.0")
                files["evidence.md"] = ("# Evidence\n" + value).encode()
                with self.assertRaises(ValidationFailed) as error:
                    self.engine.publish(self.owner, contract.archive(files))
                self.assertEqual(error.exception.code, "privacy_violation")
                self.assertIn(rule + " (evidence.md:2)", str(error.exception))
                self.assertNotIn(value, str(error.exception))
        self.assertEqual(self.volume.read_current(), generation)
        self.assertFalse((self.volume.packages / "profiles/sample").exists())
        with self.engine.session() as (_, store):
            self.assertIsNone(store.get_namespace("sample"))

    def test_package_digest_is_not_a_phone_number(self):
        digits = "138" + "0" * 8
        entry = {"sha256": "ab" + digits + "c" * 51, "name": "示例"}
        group = {"latest": "1.0.0", "versions": {"1.0.0": entry}}
        registry = {"core": group, "profiles": {"example": group}, "archivedProfiles": {}}
        contract.check_registry_metadata(registry)
        contract.check_package_group(group)
        entry["name"] = digits
        with self.assertRaisesRegex(contract.DisclosureError, "personal"):
            contract.check_registry_metadata(registry)
        entry["name"] = "示例"
        entry["sha256"] = digits
        with self.assertRaises(ValueError):
            contract.check_package_group(group)
        with self.assertRaisesRegex(contract.DisclosureError, "personal"):
            contract.check_metadata({"sha256": "ab" + digits + "c" * 51})

    def test_escaped_json_and_metadata(self):
        self.case.publish(self.owner, "sample", "1.0.0")
        generation = self.volume.read_current()
        files = fictional_profile_files("sample", "1.1.0", changes=["person@example.invalid"])
        files["profile.json"] = files["profile.json"].replace(b"@", b"\\u0040")
        with self.assertRaisesRegex(ValidationFailed, "personal"):
            self.engine.publish_version(self.owner, "sample", "1.1.0", contract.archive(files))
        for field in ("tags", "maintainers", "display_name", "description"):
            value = ["person@example.invalid"] if field in ("tags", "maintainers") else "person@example.invalid"
            with self.assertRaisesRegex(ValidationFailed, "personal"):
                self.engine.update_metadata(self.owner, "sample", **{field: value})
        with self.assertRaisesRegex(ValidationFailed, "personal"):
            self.engine.create_account(self.admin, "person@example.invalid")
        self.assertEqual(generation, self.volume.read_current())

    def test_withdraw_recovery_and_backup(self):
        self.case.publish(self.owner, "sample", "1.0.0")
        blob = profile_zip(self.engine, "sample", "1.1.0")
        self.engine.publish_version(self.owner, "sample", "1.1.0", blob)
        with self.assertRaises(Forbidden):
            self.engine.withdraw_version(self.owner, "sample", "1.1.0")

        def crash(_):
            raise RuntimeError("interrupted")

        self.engine.hooks["after_switch"] = crash
        with self.assertRaises(RuntimeError):
            self.engine.withdraw_version(self.admin, "sample", "1.1.0")
        self.engine.hooks.clear()
        self.engine.recover()
        self.assertEqual(self.engine.profile_status(self.owner, "sample")["withdrawn"], ["1.1.0"])
        with self.assertRaises(Gone):
            self.engine.publish_version(self.owner, "sample", "1.1.0", blob)
        self.case.publish(self.owner, "another", "1.0.0")
        current = self.volume.read_current()
        group = self.volume.read_registry(current)["profiles"]["sample"]
        self.assertEqual(group["latest"], "1.0.0")
        url = "profiles/sample/1.1.0/sample-1.1.0.zip"
        self.assertIn(url, self.volume.read_manifest(current)["deleted"])
        with self.assertRaises(Gone):
            catalog.package_files(self.volume, self.volume.snapshot_dir(current), "sample", "1.1.0")
        self.engine.withdraw_version(self.admin, "sample", "1.0.0")
        self.assertNotIn("sample", self.volume.read_registry(self.volume.read_current())["profiles"])
        with tempfile.TemporaryDirectory() as tmp:
            backup.export_backup(self.volume, Path(tmp) / "export")
            backup.restore_backup(Path(tmp) / "export", Path(tmp) / "restored")
            with Engine(Path(tmp) / "restored").open() as restored:
                restored.set_writes_paused(self.admin, False)
                restored.publish_version(self.owner, "sample", "1.2.0",
                                         profile_zip(restored, "sample", "1.2.0"))
                versions = restored.volume.read_registry(restored.volume.read_current())["profiles"]["sample"]
                self.assertEqual(set(versions["versions"]), {"1.2.0"})
        self.engine.delete(self.owner, "sample", confirm=True)
