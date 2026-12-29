"""No real credential, host configuration, network or installation is used."""
import json
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import package_skill
import ack_credentials as creds


class CredentialTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "credentials"
        self.url = "https://registry.example.test/mirror/registry.json"
        self.token = "ack_" + "x" * 64
        self.site_id = "a" * 32
        self.identity = {"siteId": self.site_id, "account": "author-one", "admin": False, "namespace": None,
                         "owned": [], "maintained": [], "capabilities": ["account-access"]}

    def test_directory_precedence_and_platform_defaults(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(Path, "home", return_value=self.root.parent):
            self.assertEqual(creds.credentials_dir(), self.root.parent / ".config/api-contract-kit/credentials")
            os.environ["XDG_CONFIG_HOME"] = str(self.root)
            self.assertEqual(creds.credentials_dir(), self.root / "api-contract-kit/credentials")
            os.environ["LOCALAPPDATA"] = str(self.root)
            self.assertEqual(creds.credentials_dir(platform="nt"), self.root / "api-contract-kit/credentials")
            os.environ["API_CONTRACT_KIT_CREDENTIALS_DIR"] = str(self.root)
            self.assertEqual(creds.credentials_dir(), self.root)
            self.assertEqual(creds.credentials_dir(self.root / "custom"), self.root / "custom")
            with self.assertRaises(creds.CredentialError):
                creds.credentials_dir("relative")

    def test_site_binding_and_rotation(self):
        with patch.object(creds, "_site_id", return_value=self.site_id), \
                patch.object(creds, "identify", return_value=self.identity):
            args = ("sample", self.url, "author-one", self.token)
            result = creds.configure(*args, directory=self.root)
            self.assertNotIn(self.token, str(result))
            site = self.root / "sample"
            self.assertEqual(set(p.name for p in site.iterdir()), {"site.json", "account.token"})
            self.assertNotIn(self.token, (site / "site.json").read_text())
            self.assertEqual(creds.load_site("sample", self.root)[1], self.token)
            for name, url, account in (("other", self.url, "author-one"),
                                       ("sample", self.url, "other"),
                                       ("sample", "https://other.example.test/registry.json", "author-one")):
                with self.assertRaises(creds.CredentialError):
                    creds.configure(name, url, account, self.token, directory=self.root, replace=name == "sample")
            second = "ack_" + "y" * 64
            creds.configure(*args[:3], second, directory=self.root, replace=True)
            self.assertEqual(creds.load_site("sample", self.root)[1], second)
            if os.name != "nt":
                self.assertEqual((site / "account.token").stat().st_mode & 0o777, 0o600)
                (site / "account.token").chmod(0o644)
                with self.assertRaises(creds.CredentialError):
                    creds.load_site("sample", self.root)

    def test_reject_alias_link_and_wrong_directory(self):
        with patch.object(creds, "_site_id", return_value=self.site_id), \
                patch.object(creds, "identify", return_value=self.identity):
            for name in ("../other", "foo/bar", "CON", "con", ".", "two.words"):
                with self.assertRaises(creds.CredentialError):
                    creds.configure(name, self.url, "author-one", self.token, directory=self.root)
            creds.configure("sample", self.url, "author-one", self.token, directory=self.root)
            with patch.dict(os.environ, {"API_CONTRACT_KIT_CREDENTIALS_DIR": str(self.root)}):
                with self.assertRaises(creds.CredentialError):
                    creds.load_site("sample", self.root / "missing")
            file = self.root / "sample/account.token"
            file.unlink()
            file.symlink_to(self.root / "sample/site.json")
            with self.assertRaises(creds.CredentialError):
                creds.load_site("sample", self.root)

    def test_identity_checks_before_any_credential_is_sent(self):
        with patch.object(creds, "build_opener") as opener:
            for url in ("http://example.test/registry.json", "https://example.test/../registry.json",
                        "https://example.test/registry.json?test=1"):
                with self.assertRaises(creds.CredentialError):
                    creds.identify(url, "author-one", self.token, self.site_id)
            opener.assert_not_called()
            response = opener.return_value.open.return_value.__enter__.return_value
            response.status = 200
            for change in ({"siteId": "b" * 32}, {"account": "other"}, {"namespace": "sample"}, {"admin": None}):
                response.read.return_value = json.dumps({**self.identity, **change}).encode()
                with self.assertRaises(creds.CredentialError):
                    creds.identify(self.url, "author-one", self.token, self.site_id)

    def test_same_site_across_distinct_addresses_and_concurrent_aliases(self):
        def bind(alias, url):
            try:
                creds.configure(alias, url, alias, self.token, directory=self.root)
                return True
            except creds.CredentialError:
                return False

        other = "https://other.example.test/alternate/registry.json"
        with patch.object(creds, "_site_id", return_value=self.site_id), \
                patch.object(creds, "identify", return_value=self.identity) as identify:
            with ThreadPoolExecutor(max_workers=2) as pool:
                first = pool.submit(bind, "first", self.url)
                second = pool.submit(bind, "second", other)
                self.assertEqual(int(first.result()) + int(second.result()), 1)
            self.assertEqual(identify.call_count, 1)
            self.assertFalse(bind("third", "https://REGISTRY.EXAMPLE.TEST:443/mirror/registry.json"))
            self.assertEqual(identify.call_count, 1)

    def test_legacy_upgrade_and_existing_conflict(self):
        with patch.object(creds, "_site_id", return_value=self.site_id), \
                patch.object(creds, "identify", return_value=self.identity) as identify:
            creds.configure("first", self.url, "author-one", self.token, directory=self.root)
            file = self.root / "first/site.json"
            old = {"registry": self.url, "account": "author-one"}
            file.write_text(json.dumps(old))
            creds.load_site("first", self.root)
            self.assertEqual(json.loads(file.read_bytes())["siteId"], self.site_id)
            sibling = self.root / "second"
            sibling.mkdir(mode=0o700)
            (sibling / "site.json").write_text(json.dumps({**old, "registry": "https://other.test/registry.json"}))
            (sibling / "site.json").chmod(0o600)
            identify.reset_mock()
            with self.assertRaises(creds.CredentialError):
                creds.load_site("first", self.root)
            identify.assert_not_called()

    def test_offline_legacy_binding_and_conflict_after_recovery(self):
        old_url = "https://old.example.test/registry.json"

        def offline_lookup(url):
            if url == old_url:
                raise OSError("offline")
            return self.site_id

        with patch.object(creds, "_site_id", return_value=self.site_id) as lookup, \
                patch.object(creds, "identify", return_value=self.identity) as identify:
            creds.configure("first", self.url, "author-one", self.token, directory=self.root)
            legacy = self.root / "legacy"
            legacy.mkdir(mode=0o700)
            (legacy / "site.json").write_text(json.dumps({"registry": old_url, "account": "author-two"}))
            (legacy / "site.json").chmod(0o600)
            lookup.side_effect = offline_lookup
            self.assertEqual(creds.load_site("first", self.root)[2], self.identity)
            identify.reset_mock()
            with self.assertRaises(creds.CredentialError):
                creds.configure("second", "https://new.example.test/registry.json", "author-one",
                                self.token, directory=self.root)
            lookup.side_effect = None
            with self.assertRaisesRegex(creds.CredentialError, "账号"):
                creds.load_site("first", self.root)
            with self.assertRaises(creds.CredentialError):
                creds.load_site("legacy", self.root)
            identify.assert_not_called()

    def test_failed_initial_write_can_retry_same_alias(self):
        with patch.object(creds, "_site_id", return_value=self.site_id), \
                patch.object(creds, "identify", return_value=self.identity):
            args = ("sample", self.url, "author-one", self.token)
            write = creds._write

            def fail_token_write(path, data):
                if path.name == "account.token":
                    raise OSError("write failed")
                write(path, data)

            with patch.object(creds, "_write", side_effect=fail_token_write):
                with self.assertRaises(creds.CredentialError):
                    creds.configure(*args, directory=self.root)
            self.assertFalse((self.root / "sample").exists())
            creds.configure(*args, directory=self.root)
            self.assertEqual(creds.load_site("sample", self.root)[1], self.token)

    def test_anonymous_preflight_and_explicit_switch(self):
        with patch.object(creds, "build_opener") as opener:
            calls = []
            results = iter([
                {"schemaVersion": 1, "name": "api-contract-kit", "siteId": self.site_id}, self.identity,
                {"schemaVersion": 1, "name": "api-contract-kit", "siteId": "b" * 32},
                {"schemaVersion": 1, "name": "api-contract-kit", "siteId": self.site_id},
                {**self.identity, "siteId": "b" * 32},
                {"schemaVersion": 1, "name": "api-contract-kit", "siteId": self.site_id}, self.identity,
            ])
            def respond(request, timeout):
                calls.append((request.full_url, request.has_header("Authorization")))
                response = opener.return_value.open.return_value.__enter__.return_value
                response.status = 200
                response.read.return_value = json.dumps(next(results)).encode()
                return opener.return_value.open.return_value

            opener.return_value.open.side_effect = respond
            creds.configure("sample", self.url, "author-one", self.token, directory=self.root)
            file = self.root / "sample/site.json"
            before = file.read_bytes()
            with self.assertRaises(creds.CredentialError):
                creds.load_site("sample", self.root)
            new = "https://new.example.test/registry.json"
            with self.assertRaises(creds.CredentialError):
                creds.load_site("sample", self.root, new_registry=new)
            self.assertEqual(file.read_bytes(), before)
            self.assertEqual(creds.load_site("sample", self.root, new_registry=new)[0], new)
            self.assertEqual(json.loads(file.read_bytes())["registry"], new)
            self.assertEqual([auth for _, auth in calls], [False, True, False, False, True, False, True])
            self.assertEqual(calls[3][0], new)

    def test_windows_acl_failure_rejected(self):
        with patch.object(creds.subprocess, "run") as run, patch.dict(os.environ, {"SystemRoot": "C:/Windows"}):
            run.return_value.returncode = 1
            with self.assertRaises(creds.CredentialError):
                creds._check_windows_acl(self.root)
            self.assertEqual(run.call_args.kwargs["env"]["ACK_ACL_PATH"], str(self.root))
            self.assertNotIn(self.token, str(run.call_args))
