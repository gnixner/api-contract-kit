"""End-to-end admin CLI test via subprocess on a temporary volume."""
from io import StringIO
import json
import re
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import fictional_core_zip  # noqa: E402

ADMIN = str(Path(__file__).resolve().parents[1] / "admin.py")


class CliTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.volume = str(Path(self._tmp.name) / "vol")

    def run_cli(self, *args, ok=True, volume=None):
        result = subprocess.run(
            [sys.executable, "-B", ADMIN, "--volume", volume or self.volume, *args],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
        if ok and result.returncode != 0:
            self.fail("CLI command %s failed with status %s" % (args[0], result.returncode))
        return result

    def test_interactive_token_requires_terminal(self):
        for cmd, flag in (("accounts", "--token"), ("issue", "--admin-token")):
            extra = ("--account", "example") if cmd == "issue" else ()
            result = self.run_cli(cmd, flag, "-", *extra, ok=False)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("私有交互终端", result.stderr)

    def test_remote_refuses_noninteractive_and_local_operations(self):
        for url, command in (
                ("http://example.test/registry.json", ["accounts", "--token", "-"]),
                ("https://example.test/registry.json", ["accounts", "--token", "-"]),
                ("https://example.test/registry.json", ["inspect"]),
                ("https://example.test/registry.json", ["accounts", "--token", "test-only"])):
            result = subprocess.run([sys.executable, "-B", ADMIN, "--registry", url, *command],
                                    stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=10)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(result.stdout)
            self.assertNotIn("test-only", result.stderr)
        self.assertFalse(Path(self.volume).exists())

    def test_remote_issuance_never_writes_secrets_to_redirected_stdout(self):
        import admin
        url = "https://registry.example.test/registry.json"
        token = "ack_" + "z" * 64
        for command, flags in (
                ("invite", ["--label", "作者", "--token", "-"]),
                ("issue", ["--account", "author", "--admin-token", "-"]),
                ("role", ["--account", "author", "--role", "admin", "--confirm", "author", "--token", "-"])):
            for mode in ("--registry", "--site"):
                with self.subTest(command=command, mode=mode):
                    stdout, stderr = StringIO(), StringIO()
                    stderr.isatty = lambda: True
                    args = [mode, url if mode == "--registry" else "sample", command]
                    args.extend(flags if mode == "--registry" else flags[:-2])
                    public = {"account": "author", "tokenId": "token-id"}
                    with patch.object(sys.stdin, "isatty", return_value=True), \
                            patch.object(sys, "stdout", stdout), patch.object(sys, "stderr", stderr), \
                            patch.object(admin.getpass, "getpass", return_value="test-only"), \
                            patch.object(admin.ack_credentials, "load_site", return_value=(
                                url, "test-only", {"admin": True, "capabilities": ["admin-api"]})), \
                            patch.object(admin.remote, "request", return_value={**public, "token": token}):
                        admin.main(args)
                    self.assertFalse(token in stdout.getvalue(), "令牌泄漏到标准输出")
                    self.assertEqual(json.loads(stdout.getvalue()), public)
                    self.assertEqual(stderr.getvalue().count(token), 1)

    def test_account_and_token_visibility(self):
        out = self.run_cli("init").stdout
        admin = re.search(r"ADMIN_TOKEN=(ack_\S+)", out).group(1)
        admin_id = json.loads(out.split("ADMIN_TOKEN=")[0])["adminAccount"]
        out = self.run_cli("invite", "--token", admin, "--label", "作者").stdout
        author = re.search(r"TOKEN=(ack_\S+)", out).group(1)
        account = json.loads(out.split("TOKEN=")[0])["account"]
        for command, token, extra, code in (
            ("accounts", "invalid", (), "unauthorized"),
            ("accounts", author, (), "forbidden"),
            ("tokens", author, ("--account", admin_id), "forbidden"),
        ):
            result = self.run_cli(command, "--token", token, *extra, ok=False)
            self.assertIn(code, result.stderr)
            self.assertFalse(result.stdout)

        from helpers import profile_zip
        from registryd.engine import Engine
        with Engine(self.volume) as engine:
            engine.core_upgrade(engine.authenticate(admin), fictional_core_zip())
            owner = engine.authenticate(author)
            engine.publish(owner, profile_zip(engine, "sample", "1.0.0"))
            scoped_id, scoped = engine.issue_token(owner, account, "sample")
        rows = json.loads(self.run_cli("tokens", "--token", author).stdout)
        self.assertEqual({row["account"] for row in rows}, {account})
        self.assertEqual(len(rows), 2)
        visible = json.loads(self.run_cli("tokens", "--token", scoped).stdout)
        self.assertEqual([row["id"] for row in visible], [scoped_id])
        self.run_cli("revoke", "--admin-token", admin, "--token-id", scoped_id)
        self.assertIn("unauthorized", self.run_cli("tokens", "--token", scoped, ok=False).stderr)
        self.run_cli("freeze", "--token", admin, "--account", account)
        self.assertIn("forbidden", self.run_cli("tokens", "--token", author, ok=False).stderr)

    def test_full_admin_flow(self):
        out = self.run_cli("init", "--label", "管理员甲").stdout
        admin_token = re.search(r"ADMIN_TOKEN=(ack_\S+)", out).group(1)
        account = json.loads(out.split("ADMIN_TOKEN=")[0])["adminAccount"]

        status = json.loads(self.run_cli("status").stdout)
        self.assertEqual(status["current"], None)

        out = self.run_cli("invite", "--token", admin_token, "--label", "作者乙").stdout
        author_account = json.loads(out.split("TOKEN=")[0])["account"]
        author_token = re.search(r"TOKEN=(ack_\S+)", out).group(1)

        core_zip = Path(self._tmp.name) / "core.zip"
        core_zip.write_bytes(fictional_core_zip())
        result = self.run_cli("core-upgrade", "--token", admin_token,
                              "--zip", str(core_zip))
        self.assertEqual(json.loads(result.stdout)["result"]["core"], "1.0.0")

        status = json.loads(self.run_cli("status").stdout)
        self.assertEqual(status["current"], "000001")
        self.assertEqual(status["coreVersions"], ["1.0.0"])

        accounts = json.loads(self.run_cli("accounts", "--token", admin_token).stdout)
        self.assertEqual({a["id"] for a in accounts}, {account, author_account})
        issued = self.run_cli("issue", "--admin-token", admin_token, "--account", author_account)
        token_id = json.loads(issued.stdout.split("TOKEN=")[0])["tokenId"]
        self.run_cli("revoke", "--admin-token", admin_token, "--token-id", token_id)

        # non-admin cannot invite
        bad = self.run_cli("invite", "--token", author_token, "--label", "丙", ok=False)
        self.assertNotEqual(bad.returncode, 0)
        self.assertIn("forbidden", bad.stderr)

        # freeze blocks authentication
        out = self.run_cli("invite", "--token", admin_token, "--label", "作者丙").stdout
        frozen_account = json.loads(out.split("TOKEN=")[0])["account"]
        self.run_cli("freeze", "--token", admin_token, "--account", frozen_account)
        tokens = json.loads(self.run_cli("tokens", "--token", admin_token,
                                         "--account", frozen_account).stdout)
        self.assertTrue(all(t["status"] == "revoked" for t in tokens))

        # export / verify / restore round trip
        dest = str(Path(self._tmp.name) / "backup")
        exported = json.loads(self.run_cli("export", "--dest", dest).stdout)
        verified = json.loads(self.run_cli("verify-export", "--dir", dest).stdout)
        self.assertEqual(verified["current"], exported["current"])
        restored = str(Path(self._tmp.name) / "restored")
        result = json.loads(self.run_cli("restore", "--dir", dest, "--dest", restored).stdout)
        self.assertEqual(result["current"], exported["current"])
        status = json.loads(self.run_cli("status", volume=restored).stdout)
        self.assertEqual(status["current"], exported["current"])

    def test_core_upgrade_rejects_bad_zip(self):
        out = self.run_cli("init").stdout
        admin_token = re.search(r"ADMIN_TOKEN=(ack_\S+)", out).group(1)
        bad_zip = Path(self._tmp.name) / "bad.zip"
        bad_zip.write_bytes(b"not a zip")
        result = self.run_cli("core-upgrade", "--token", admin_token,
                              "--zip", str(bad_zip), ok=False)
        self.assertIn("validation_failed", result.stderr)

    def test_cli_engine_operations_serialize_across_processes(self):
        """Real cross-process ordering: a CLI core-upgrade running in a
        subprocess and an in-process engine publish serialize on the same lock;
        both succeed and the final state is consistent."""
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        from helpers import fictional_core_zip, profile_zip
        from registryd.engine import Engine

        out = self.run_cli("init", "--label", "管理员").stdout
        admin_token = re.search(r"ADMIN_TOKEN=(ack_\S+)", out).group(1)
        zip10 = Path(self._tmp.name) / "core-1.0.0.zip"
        zip10.write_bytes(fictional_core_zip("1.0.0"))
        zip11 = Path(self._tmp.name) / "core-1.1.0.zip"
        zip11.write_bytes(fictional_core_zip("1.1.0"))
        self.run_cli("core-upgrade", "--token", admin_token, "--zip", str(zip10))

        engine = Engine(self.volume).open()
        try:
            actor = engine.authenticate(admin_token)
            proc = subprocess.Popen(
                [sys.executable, "-B", ADMIN, "--volume", self.volume,
                 "core-upgrade", "--token", admin_token, "--zip", str(zip11)],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            # 与 CLI 进程并发执行真实引擎写操作：必须串行成功
            response = engine.publish(actor, profile_zip(engine, "acme-xp", "1.0.0"))
            stdout, stderr = proc.communicate(timeout=60)
            self.assertEqual(proc.returncode, 0, stderr)
            status = json.loads(self.run_cli("status").stdout)
            self.assertEqual(set(status["coreVersions"]), {"1.0.0", "1.1.0"})
            registry = engine.volume.read_registry(status["current"])
            self.assertIn("acme-xp", registry["profiles"])
            self.assertIn(response["generation"], {"000002", "000003"})
            self.assertFalse(engine.pending_operations())
        finally:
            engine.close()


if __name__ == "__main__":
    unittest.main()
