import gzip
import http.client
from html import unescape
import io
import os
import json
import re
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from zipfile import ZipFile

from helpers import VolumeCase, profile_zip, frontend, fictional_core_zip
from registryd import ack_contract as contract
from registryd.http import Server
from registryd.volume import Volume
from registryd.engine import Engine


class HttpTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.case = VolumeCase(temp.name)
        self.addCleanup(self.case.cleanup)
        self.engine = self.case.engine
        self.account, self.token = self.engine.create_account(self.case.admin, "作者")
        self.server = Server(("127.0.0.1", 0), self.engine, "/mirror/", frontend=frontend())
        self.addCleanup(self.server.server_close)
        thread = threading.Thread(target=self.server.serve_forever, args=(0.02,))
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)

    def request(self, method, path, status=200, body=None, key="test", token=None):
        conn = http.client.HTTPConnection(*self.server.server_address, timeout=10)
        self.addCleanup(conn.close)
        headers = {"Authorization": "Bearer " + (token or self.token), "Idempotency-Key": key}
        if isinstance(body, bytes):
            headers["Content-Type"] = "application/zip"
        elif body is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(body)
        if isinstance(body, bytes) and len(body) > 2097152:
            headers["Content-Length"] = str(len(body))
            body = None
        conn.request(method, "/mirror/" + path, body, headers)
        response = conn.getresponse()
        data = response.read()
        self.assertEqual(response.status, status, path)
        cache = "public, max-age=31536000, immutable" if path.startswith("assets/") and status == 200 else "no-store"
        self.assertEqual(response.getheader("Cache-Control"), cache)
        return json.loads(data) if response.getheader("Content-Type") == "application/json" else data

    @unittest.skipUnless(frontend(), "独立服务模式")
    def test_site_routes_under_prefix(self):
        self.case.publish(self.case.admin, "sample", "1.0.0", name="<b>示例</b>")
        for path in ("", "core/", "profiles/", "profiles/sample/", "profiles/sample"):
            page = self.request("GET", path)
            self.assertIn(b'<base href="/mirror/">', page)
            section = "home" if not path else "directory" if path == "profiles/" else "detail"
            self.assertIn(f'id="{section}">'.encode(), page)
        self.assertIn(b'profiles/sample/', self.request("GET", "profiles/"))
        self.assertIn(b'&lt;b&gt;', self.request("GET", "profiles/sample/"))
        self.assertIn("虚构核心".encode(), self.request("GET", "core/"))
        self.request("GET", "core/?doc=../registry.db", 404)
        assets = re.findall(rb'(?:src|href)="\./(assets/[^"]+)"', page)
        self.assertEqual({asset.rsplit(b".", 1)[-1] for asset in assets}, {b"js", b"css"})
        for asset in assets:
            self.assertTrue(self.request("GET", asset.decode()))
        script = next(asset.decode() for asset in assets if asset.endswith(b".js"))
        conn = http.client.HTTPConnection(*self.server.server_address, timeout=10)
        self.addCleanup(conn.close)
        conn.request("GET", "/mirror/" + script, headers={"Accept-Encoding": "gzip, br"})
        response = conn.getresponse()
        self.assertEqual(response.getheader("Content-Encoding"), "gzip")
        self.assertEqual(response.getheader("Vary"), "Accept-Encoding")
        self.assertEqual(gzip.decompress(response.read()), self.request("GET", script))
        css = self.request("GET", next(asset.decode() for asset in assets if asset.endswith(b".css")))
        fonts = re.findall(rb"[a-zA-Z0-9_-]+\.woff2", css)
        self.assertEqual(len(fonts), 2)
        for font in fonts:
            self.assertTrue(self.request("GET", "assets/" + font.decode()).startswith(b"wOF2"))
        self.assertIn(b"SIL OPEN FONT LICENSE", self.request("GET", "geist-license.txt"))
        self.assertIn(b"Lucide", self.request("GET", "third-party-licenses.txt"))
        self.request("GET", "assets/../private.woff2", 404)
        self.request("GET", "assets/../src/app.ts", 404)
        self.request("GET", "package.json", 404)
        self.request("GET", "profiles/sample/1.0.0/missing.zip", 404)
        self.request("GET", "docs/core/../scripts/manage.py", 404)

    def test_versioned_files(self):
        from helpers import fictional_profile_files
        files = fictional_profile_files("sample", "1.0.0")
        files["PROFILE.md"] = b"# First"
        self.request("POST", "api/v1/profiles", 422, contract.archive(files), key="missing")
        files["PROFILE.md"] = "# First\n\n## 特性\n\n核对订单权限和重复提交的处理规则。".encode()
        self.request("POST", "api/v1/profiles", 201, contract.archive(files))
        self.request("PUT", "api/v1/profiles/sample/versions/1.1.0",
                     body=profile_zip(self.engine, "sample", "1.1.0"), key="update")
        path = "api/v1/files/sample/1.0.0"
        self.assertEqual(self.request("GET", path)["files"], sorted(files))
        self.assertEqual(self.request("GET", path + "?file=PROFILE.md")["text"], files["PROFILE.md"].decode())
        data = self.request("GET", "api/v1/page-data?route=profiles/sample&version=1.0.0")
        self.assertEqual(data["text"], files["PROFILE.md"].decode())
        self.assertEqual(data["listing"], self.request("GET", path))
        self.assertEqual(data["package"]["id"], "sample")
        self.assertNotIn("docs", data["package"])
        if self.server.frontend:
            page = self.request("GET", "profiles/sample/?version=1.0.0")
            self.assertIn(b"# First", page)
            listing = json.loads(unescape(re.search(rb'data-listing="([^"]+)"', page)[1].decode()))
            self.assertEqual(listing, self.request("GET", path))
            info = json.loads(unescape(re.search(rb'data-package="([^"]+)"', page)[1].decode()))
            self.assertEqual(info["id"], "sample")
            self.assertNotIn("docs", info)
        self.request("GET", path + "?file=../registry.db", 404)
        self.request("GET", path + "?file=profile.json/../PROFILE.md", 404)
        self.request("GET", "api/v1/files/sample/9.0.0", 404)
        self.request("DELETE", "api/v1/profiles/sample?confirm=true", key="delete")
        self.request("GET", path, 410)
        self.request("GET", path + "?file=PROFILE.md", 410)

    def test_admin_is_opt_in_and_scoped(self):
        path = "api/v1/admin/accounts"
        self.request("GET", path, 404, token=self.case.admin_plain)
        self.server.admin_api = True
        self.request("GET", path, 403)
        self.request("GET", path, 401, token="invalid")
        self.request("POST", path, 400, {"label": "作者"}, token=self.case.admin_plain)
        self.request("POST", path, 400, {"label": "作者", "admin": True}, "a" * 32, self.case.admin_plain)
        self.assertEqual(len(self.request("GET", path, token=self.case.admin_plain)), 2)
        self.request("POST", "api/v1/admin/tokens/" + self.case.admin.token_id + "/revoke",
                     409, {}, "b" * 32, self.case.admin_plain)

    def test_admin_invite_issue_and_lost_response(self):
        self.server.admin_api = True
        root, token = "api/v1/admin/", self.case.admin_plain
        key = "a" * 32
        invite = {"account": "author-one", "label": "虚构作者"}
        first = self.request("POST", root + "accounts", 201, invite, key, token)
        self.request("POST", root + "accounts", 409, invite, key, token)
        status = self.request("GET", root + "requests/" + key, token=token)
        self.assertEqual(status["result"], {"account": "author-one", "tokenId": first["tokenId"]})
        self.assertNotIn(first["token"], str(status))
        self.request("GET", root + "requests/" + key, 403, token=first["token"])
        self.request("POST", root + "tokens/" + first["tokenId"] + "/revoke", 200, {}, "b" * 32, token)
        self.request("GET", root + "accounts", 401, token=first["token"])
        issued = self.request("POST", root + "tokens", 201, {"account": "author-one"}, "c" * 32, token)
        self.request("POST", root + "tokens", 409, {"account": "author-one"}, "c" * 32, token)
        self.request("POST", root + "accounts/author-one/status", 200, {"status": "frozen"}, "d" * 32, token)
        self.request("GET", root + "accounts", 403, token=issued["token"])
        self.request("POST", root + "accounts/author-one/status", 200, {"status": "active"}, "e" * 32, token)
        self.request("POST", root + "accounts/author-one/status", 200, {"status": "frozen"}, "d" * 32, token)
        self.assertEqual(self.engine.accounts(self.case.admin)[-1]["status"], "active")
        self.request("POST", root + "accounts/author-one/status", 409, {"status": "active"}, "d" * 32, token)
        rows = self.request("GET", root + "tokens?account=author-one", token=token)
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(row["status"] == "revoked" for row in rows))
        self.assertNotIn(issued["token"], str(rows))

    def test_admin_core_and_irreversible_actions(self):
        self.server.admin_api = True
        root, token = "api/v1/admin/", self.case.admin_plain
        self.case.publish(self.case.admin, "sample", "1.0.0")
        self.engine.publish_version(self.case.admin, "sample", "1.1.0", profile_zip(self.engine, "sample", "1.1.0"))
        path = root + "profiles/sample/withdraw-version"
        self.request("POST", path, 422, {"version": "1.0.0"}, "a" * 32, token)
        body = {"version": "1.0.0", "confirm": "sample@1.0.0"}
        first = self.request("POST", path, 200, body, "a" * 32, token)
        self.assertEqual(self.request("POST", path, 200, body, "a" * 32, token), first)
        self.request("GET", "profiles/sample/1.0.0/sample-1.0.0.zip", 410)
        path = root + "profiles/sample/takedown"
        self.request("POST", path, 422, {"hard": True, "confirm": "other"}, "b" * 32, token)
        self.request("POST", path, 200, {"hard": True, "confirm": "sample"}, "b" * 32, token)
        self.request("GET", "profiles/sample/1.1.0/sample-1.1.0.zip", 410)
        self.request("GET", "api/v1/files/sample/1.1.0", 410)
        self.assertIn("sample", self.request("GET", "catalog.json")["deleted"])
        detail = self.request("GET", "api/v1/page-data?route=profiles/sample/")
        self.assertTrue(detail["deleted"])
        self.request("POST", root + "core", 200, fictional_core_zip("1.2.0"), "c" * 32, token)
        self.engine.set_writes_paused(self.case.admin, True)
        self.request("POST", root + "core", 503, fictional_core_zip("1.3.0"), "d" * 32, token)
        self.request("GET", root + "accounts", 200, token=token)

    def test_shared_public_and_authenticated_site_id(self):
        identity = self.request("GET", "api/v1/me")
        self.assertRegex(identity["siteId"], r"^[0-9a-f]{32}$")
        for path in ("registry.json", "catalog.json", "api/v1/registry", "api/v1/catalog"):
            self.assertEqual(self.request("GET", path)["siteId"], identity["siteId"])
        self.engine.core_upgrade(self.case.admin, fictional_core_zip("1.1.0"))
        self.assertEqual(self.request("GET", "registry.json")["siteId"], identity["siteId"])

    def test_admin_author_permissions_follow_project_roles(self):
        base = "api/v1/profiles"
        admin = self.case.admin_plain
        blob = profile_zip(self.engine, "sample", "1.0.0")
        self.request("POST", base, 201, profile_zip(self.engine, "owned", "1.0.0"), key="own", token=admin)
        self.request("POST", base, 201, blob)
        self.request("PUT", base + "/sample/versions/1.1.0", 403,
                     profile_zip(self.engine, "sample", "1.1.0"), "not-owner", admin)
        self.request("PATCH", base + "/sample/metadata", 403,
                     {"maintainers": ["接口组"]}, "meta", admin)
        result = self.request("GET", base + "/sample/status", token=admin)
        self.assertEqual(result["maintainers"], [])

    def test_single_token_project_roles_and_legacy_conversion(self):
        admin = self.case.admin_plain
        base = "api/v1/profiles/"
        self.request("POST", base[:-1], 201, profile_zip(self.engine, "owned", "1.0.0"), key="own", token=admin)
        self.request("POST", base[:-1], 201, profile_zip(self.engine, "sample", "1.0.0"), key="other")
        target = self.case.admin.account_id
        legacy = self.request("PUT", base + "sample/collaborators/" + target, 201, {}, "legacy")["token"]
        scoped = self.request("GET", "api/v1/me", token=legacy)
        self.assertFalse(scoped["admin"])
        self.assertEqual(scoped["maintained"], ["sample"])
        self.request("GET", base + "sample/access", 403, token=admin)
        self.assertEqual(self.request("GET", base + "sample/access")["legacy"], [target])
        path = base + "sample/access/" + target
        self.request("PUT", path, 409, {}, "no-conversion")
        result = self.request("PUT", path, 200, {"convertLegacy": True}, "convert")
        self.assertEqual(result["revokedTokens"], 1)
        self.request("GET", "api/v1/me", 401, token=legacy)
        self.request("PUT", base + "sample/collaborators/" + target, 409, {}, "duplicate")
        identity = self.request("GET", "api/v1/me", token=admin)
        self.assertEqual((identity["owned"], identity["maintained"]), (["owned"], ["sample"]))
        blob = profile_zip(self.engine, "sample", "1.1.0")
        url = base + "sample/versions/1.1.0"
        op = self.request("PUT", url, 200, blob, "version", admin)
        self.request("PATCH", base + "sample/metadata", 403, {"maintainers": ["甲"]}, "name", admin)
        self.request("DELETE", path, 200, key="remove")
        self.request("PUT", url, 403, blob, "version", admin)
        self.request("GET", "api/v1/operations/" + op["operation"], 200, token=admin)
        self.request("GET", base + "owned/status", 200, token=admin)

    def test_admin_role_rotation_is_atomic(self):
        self.server.admin_api = True
        root = "api/v1/admin/"
        token, account = self.case.admin_plain, self.account
        key = "a" * 32
        path = root + "accounts/" + account + "/role"
        body = {"role": "admin", "confirm": account}
        self.request("POST", path, 422, {"role": "admin", "confirm": "wrong"}, key, token)
        result = self.request("POST", path, 201, body, key, token)
        self.request("POST", path, 409, body, key, token)
        self.request("GET", "api/v1/me", 401, token=self.token)
        query = self.request("GET", root + "requests/" + key, token=token)
        self.assertEqual(query["result"]["tokenId"], result["tokenId"])
        self.assertNotIn("token", query["result"])
        self.request("GET", root + "accounts", token=result["token"])
        self.request("POST", path, 409, {"role": "author", "confirm": account}, "b" * 32, result["token"])
        self.request("POST", path, 200, {"role": "author", "confirm": account}, "c" * 32, token)
        self.request("GET", root + "accounts", 403, token=result["token"])

    def test_author_flow(self):
        base = "api/v1/profiles"
        pid = "sample"
        blob = profile_zip(self.engine, pid, "1.0.0")
        result = self.request("POST", base, 201, blob)
        self.assertEqual(self.request("POST", base, 200, blob), result)
        self.request("GET", "api/v1/operations/" + result["operation"])
        self.request("PATCH", base + "/sample/metadata", body={"description": "简介",
                     "maintainers": ["文档组", "文档组", "接口组"]}, key="meta")
        grant = base + "/sample/collaborators/" + self.account
        issued = self.request("PUT", grant, 201, {}, "issue")
        self.request("PUT", grant, 409, {}, "issue")
        scoped = issued["token"]
        self.request("PATCH", base + "/sample/metadata", 403, {"maintainers": []}, "deny-meta", scoped)
        self.request("PATCH", base + "/sample/metadata", body={"tags": ["示例"]}, key="tags", token=scoped)
        self.assertEqual(self.request("GET", "catalog.json")["profiles"][0]["maintainers"], ["文档组", "接口组"])
        self.assertEqual(self.request("GET", base + "/sample/status")["maintainers"], ["文档组", "接口组"])
        page = self.request("GET", "api/v1/page-data?route=profiles/sample")
        self.assertEqual(page["package"]["maintainers"], ["文档组", "接口组"])
        if self.server.frontend:
            self.assertIn("文档组".encode(), self.request("GET", "profiles/sample/"))
        else:
            self.request("GET", "profiles/sample/", 404)
        self.request("POST", base, 403, profile_zip(self.engine, "other", "1.0.0"), "other", scoped)
        self.request("DELETE", base + "/sample?confirm=true", 403, key="deny", token=scoped)
        self.request("PUT", base + "/sample/versions/1.1.0", body=profile_zip(
            self.engine, pid, "1.1.0"), key="update", token=scoped)
        self.request("POST", base + "/sample/deprecate", key="stop")
        group = self.request("GET", "registry.json")["profiles"][pid]
        self.assertEqual(group["status"], "deprecated")
        for entry in group["versions"].values():
            self.request("GET", entry["url"])
        self.request("DELETE", base + "/sample?confirm=true", key="delete")
        self.request("GET", base + "/sample/status", 401, token=scoped)
        for entry in group["versions"].values():
            self.request("GET", entry["url"], 410)
        self.request("GET", "profiles/sample/0.0.1/unknown.zip", 404)
        self.request("GET", "packages/registry.db", 404)
        self.request("POST", base, 409, blob, "reuse")
        self.request("POST", base, 201, profile_zip(self.engine, "new-sample", "1.0.0"), "new")
        self.request("GET", group["versions"]["1.0.0"]["url"], 410)

    def test_direct_upload_privacy_and_withdrawal(self):
        from helpers import fictional_profile_files
        volume = self.engine.volume
        base = "api/v1/profiles"
        original = profile_zip(self.engine, "sample", "1.0.0")
        for version in ("1.0.0", "1.1.0"):
            with self.subTest(version=version):
                first = version == "1.0.0"
                files = fictional_profile_files("sample", version)
                files["evidence.md"] = b"person@example.invalid"
                current = volume.read_current()
                packages = {p for p in volume.packages.rglob("*") if p.is_file()}
                result = self.request("POST" if first else "PUT",
                                      base if first else base + "/sample/versions/" + version,
                                      422, contract.archive(files), key="invalid-" + version)
                self.assertEqual(result["error"]["code"], "privacy_violation")
                self.assertNotIn("person@", str(result))
                self.assertEqual(volume.read_current(), current)
                self.assertEqual({p for p in volume.packages.rglob("*") if p.is_file()}, packages)
                with self.engine.session() as (_, store):
                    self.assertEqual(store.get_namespace("sample") is None, first)
                    self.assertIsNone(store.get_version("sample", version))
                if first:
                    self.request("POST", base, 201, original)
                else:
                    self.assertEqual(self.request("GET", "profiles/sample/1.0.0/sample-1.0.0.zip"), original)
        self.engine.withdraw_version(self.case.admin, "sample", "1.0.0")
        self.request("GET", "profiles/sample/1.0.0/sample-1.0.0.zip", 410)
        self.request("GET", "api/v1/files/sample/1.0.0", 410)
        self.assertNotIn("sample", self.request("GET", "registry.json")["profiles"])
        self.assertEqual(self.request("GET", "catalog.json")["profiles"], [])

    def test_invalid_upload(self):
        self.request("POST", "api/v1/profiles", 422, b"broken")
        self.request("POST", "api/v1/profiles", 413, b"x" * 2097153)
        from zipfile import ZIP_DEFLATED
        buffer = io.BytesIO()
        with ZipFile(buffer, "w", ZIP_DEFLATED) as archive:
            archive.writestr("PROFILE.md", b"x" * 2097153)
        self.request("POST", "api/v1/profiles", 413, buffer.getvalue())
        self.request("POST", "api/v1/profiles", 401, b"broken", token="invalid")

    def test_original_client(self):
        if not os.getenv("ACK_BASELINE_RECORD"):
            self.skipTest("历史回归须显式指定可信记录与原始 ZIP")
        record = Path(os.environ["ACK_BASELINE_RECORD"])
        archive = Path(os.environ["ACK_BASELINE_ZIP"])
        doc = json.loads(record.read_text())
        volume = Volume.init(self.root / "migration")
        engine = Engine(volume.path).open()
        _, _, token = engine.bootstrap_admin("管理员")
        admin = engine.authenticate(token)
        owner, plain = engine.create_account(admin, "作者")
        engine.import_site(admin, record, archive, dict.fromkeys(doc["profiles"], owner))
        self.server.engine = engine
        self.token = plain
        registry = self.request("GET", "registry.json")
        self.assertEqual(volume.read_manifest(volume.read_current())["packages"], doc["packages"])
        for pid, group in registry.get("archivedProfiles", {}).items():
            version = group["latest"]
            url = group["versions"][version]["url"]
            engine.withdraw_version(admin, pid, version)
            self.request("GET", url, 410)
            engine.recover()
            self.assertIn(url, volume.read_manifest(volume.read_current())["deleted"])
        self.assertIn("1.4.0", registry["core"]["versions"], "历史回归需要原始核心 1.4.0")
        core = registry["core"]["versions"]["1.4.0"]
        self.assertTrue(self.request("GET", "docs/core/references/builder.md"))
        self.assertEqual(self.request("GET", "api/v1/page-data?route=core&version=1.4.0")["name"], "docs/usage.md")
        with ZipFile(io.BytesIO(self.request("GET", core["url"]))) as package:
            listing = self.request("GET", "api/v1/files/core/1.4.0")
            self.assertEqual(listing["files"], sorted(
                name.split("/", 1)[1] for name in package.namelist() if not name.endswith("/")))
            source = self.request("GET", "api/v1/files/core/1.4.0?file=scripts/manage.py")
            self.assertEqual(source["text"].encode(), package.read("api-contract-kit/scripts/manage.py"))
            package.extractall(self.root)
        app = self.root / "api-contract-kit"

        def run(*args):
            return json.loads(subprocess.check_output(
                [sys.executable, "-B", str(app / "scripts/manage.py"), *args], cwd=self.root))

        url = "http://127.0.0.1:%d/mirror/registry.json" % self.server.server_port
        run("configure", "--registry", url, "--allow-http")
        pid = "fiction-client"
        self.request("POST", "api/v1/profiles", 201, profile_zip(engine, pid, "1.0.0"))
        run("install", pid)
        self.assertEqual(run("resolve", "--profile", pid)["version"], "1.0.0")
        self.request("PUT", "api/v1/profiles/" + pid + "/versions/1.1.0",
                     body=profile_zip(engine, pid, "1.1.0"), key="next")
        self.assertTrue(run("check")["profiles"][pid]["update"])
        run("update", pid)
        self.request("DELETE", "api/v1/profiles/" + pid + "?confirm=true", key="delete")
        self.assertEqual(run("check")["profiles"][pid]["status"], "not listed")
        self.assertEqual(run("resolve", "--profile", pid)["version"], "1.1.0")
