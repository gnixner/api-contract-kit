"""Exercise the installed Skill author guide against an isolated registry."""
import pty
import re
import shlex
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import urlopen
from zipfile import ZipFile

from helpers import VolumeCase, frontend
from registryd.http import Server

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
if (ROOT / "scripts/package_skill.py").is_file():
    import package_skill as pkg


@unittest.skipUnless(frontend() and (ROOT / "scripts/package_skill.py").is_file(), "跨组件验收")
class AuthorGuideTest(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.case = VolumeCase(work.name)
        self.addCleanup(self.case.cleanup)
        bundle = pkg.build(self.root, "", pkg.common)
        self.case.engine.core_upgrade(self.case.admin, bundle.read_bytes())
        server = Server(("127.0.0.1", 0), self.case.engine, "/mirror/", frontend=frontend())
        thread = threading.Thread(target=server.serve_forever, args=(0.02,))
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        self.base = f"http://127.0.0.1:{server.server_port}/mirror/"
        self.app = self.root / pkg.name
        core = self.registry()["core"]["versions"][pkg.version]
        with ZipFile(bundle) as archive:
            self.assertEqual(self.get(core["url"]), bundle.read_bytes())
            archive.extractall(self.root)
        guide = (self.app / "references/author.md").read_bytes()
        self.assertEqual(self.get("docs/core/references/author.md"), guide)
        self.steps = {}
        for line in guide.decode().splitlines():
            if line.startswith("python3 scripts/author.py "):
                command = shlex.split(line)[2]
                self.assertNotIn(command, self.steps)
                self.steps[command] = line
        self.pid = "studio-booking"
        self.src = self.root / self.pid
        self.values = {"ID": self.pid, "REGISTRY": self.base + "registry.json"}

    def get(self, path):
        with urlopen(self.base + path, timeout=10) as response:
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            return response.read()

    def registry(self):
        return json.loads(self.get("registry.json"))

    def invite(self, label):
        result = subprocess.run(
            [sys.executable, "-B", str(ROOT / "server/admin.py"), "--volume",
             self.case.volume_path, "invite", "--label", label, "--token", self.case.admin_plain],
            capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, "邀请失败")
        public, _, token = result.stdout.partition("TOKEN=")
        return json.loads(public)["account"], token.strip()

    def author(self, command, token="", *, error=None, **values):
        self.values.update(values)
        args = [sys.executable, "-B", "scripts/author.py"]
        for arg in shlex.split(self.steps[command])[2:]:
            args.append(self.values[arg[1:]] if arg.startswith("$") else arg)
        if command != "prepare":
            args.append("--allow-http")
        env = {"PATH": os.environ["PATH"], "HOME": str(self.root), "API_CONTRACT_KIT_TOKEN": token}
        result = subprocess.run(args, cwd=self.app, env=env, capture_output=True, text=True, timeout=40)
        if token:
            self.assertTrue(token not in result.stdout and token not in result.stderr, "令牌泄漏")
        if error:
            self.assertNotEqual(result.returncode, 0, command)
            self.assertIn(error, result.stderr)
            return
        self.assertEqual(result.returncode, 0, f"作者命令失败：{command}")
        return json.loads(result.stdout)

    def grant(self, token, account):
        # Simulate a private terminal. The one-time secret must never reach stdout.
        self.values.update(ACCOUNT=account, KEY="grant")
        args = [sys.executable, "-B", "scripts/author.py"]
        args.extend(self.values[arg[1:]] if arg.startswith("$") else arg
                    for arg in shlex.split(self.steps["grant"])[2:])
        args.append("--allow-http")
        master, slave = pty.openpty()
        try:
            result = subprocess.run(args, cwd=self.app, stdin=slave, stderr=slave, stdout=subprocess.PIPE,
                                    env={**os.environ, "API_CONTRACT_KIT_TOKEN": token}, timeout=30)
            self.assertEqual(result.returncode, 0)
            response = json.loads(result.stdout)
            self.assertEqual(set(response), {"tokenId"})
            secret = re.search(rb"ack_[A-Za-z0-9_-]{64}", os.read(master, 4096))
            self.assertIsNotNone(secret)
            return response["tokenId"], secret.group().decode()
        finally:
            os.close(master)
            os.close(slave)

    def package(self, version):
        path = self.client_tool("package", self.src, "--out", self.root / "out")
        self.values.update(VERSION=version, ZIP=str(path / f"{self.pid}-{version}.zip"))
        info = self.author("prepare")
        self.assertEqual((info["profile"], info["version"]), (self.pid, version))
        self.values.update(SHA256=info["sha256"])

    def client_tool(self, *args):
        result = subprocess.run([sys.executable, "-B", "scripts/profile_tool.py", *args],
                                cwd=self.app, capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        return Path(result.stdout.strip())

    def client(self, *args):
        result = subprocess.run([sys.executable, "-B", "scripts/manage.py", *args],
                                cwd=self.app, capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_published_examples(self):
        _, token = self.invite("预约作者")
        collaborator, _ = self.invite("协作者")
        pid = self.pid
        self.assertNotIn(b'authors/', self.get("profiles/"))
        src = self.src
        self.client_tool("init", src, "--id", pid, "--name", "预约服务")
        for path in src.glob("*.md"):
            text = path.read_text(encoding="utf8")
            text = text.replace("[TODO] 用一句话说明项目场景和可核查的规则。",
                                "核对预约取消、名额归还和查询权限。")
            path.write_text(text.replace("[TODO]", "虚构预约规则。"), encoding="utf8")
        self.package("1.0.0")
        digest = self.values["SHA256"]
        self.author("publish", token, error="ZIP 已变化", SHA256="0" * 64, KEY="first")
        self.assertNotIn(pid, self.registry()["profiles"])
        published = self.author("publish", token, SHA256=digest)
        self.assertTrue(published["verified"])
        self.assertEqual(self.author("publish", token), published)
        self.assertEqual(self.author("operation", token, OPERATION=published["operation"])["status"], "done")
        self.assertEqual(self.author("status", token)["status"], "active")
        self.assertTrue(self.author("verify")["verified"])
        self.author("metadata", token, KEY="meta")
        catalog = json.loads(self.get("catalog.json"))
        item = next(item for item in catalog["profiles"] if item["id"] == pid)
        self.assertEqual((item["author"], item["maintainers"]), ("预约作者", ["接口组"]))
        if os.environ.get("ACK_ACCEPTANCE_BROWSER"):
            subprocess.run(["node", str(ROOT / "site/tests/acceptance.mjs"), self.base, pid],
                           check=True, timeout=90)
        self.author("grant", token, error="私有交互终端", ACCOUNT=collaborator, KEY="grant")
        token_id, scoped = self.grant(token, collaborator)
        self.author("metadata", scoped, error="403", KEY="deny-meta")
        self.author("delete", scoped, error="403", KEY="deny-delete")
        meta = src / "profile.json"
        data = json.loads(meta.read_text())
        data.update(version="1.1.0", changes=["增加归还规则"])
        meta.write_text(json.dumps(data), encoding="utf8")
        (src / "CHANGELOG.md").write_text("# 1.1.0\n\n增加归还规则。", encoding="utf8")
        self.package("1.1.0")
        self.author("publish-version", scoped, error="目标 ID 或版本", VERSION="1.2.0", KEY="update")
        self.assertTrue(self.author("publish-version", scoped, VERSION="1.1.0")["verified"])
        self.author("revoke", token, TOKEN_ID=token_id, KEY="revoke")
        self.author("status", scoped, error="401")
        self.author("deprecate", token, KEY="stop")
        self.assertEqual(self.registry()["profiles"][pid]["status"], "deprecated")
        self.client("configure", "--registry", self.base + "registry.json", "--allow-http")
        self.client("install", pid)
        self.assertEqual(self.client("doctor")["integrity"], "ok")
        self.author("activate", token, KEY="activate")
        group = self.registry()["profiles"][pid]
        self.assertNotIn("status", group)
        self.assertEqual(group["latest"], "1.1.0")
        command = self.steps["delete"]
        self.steps["delete"] = command.replace('--confirm "$ID"', '--confirm "wrong"')
        self.author("delete", token, error="目标 ID 完全一致", KEY="delete")
        self.steps["delete"] = command
        self.assertIn(pid, self.registry()["profiles"])
        self.author("delete", token, KEY="delete")
        self.assertNotIn(pid, self.registry()["profiles"])
        for entry in group["versions"].values():
            with self.assertRaises(HTTPError) as error:
                self.get(entry["url"])
            self.addCleanup(error.exception.close)
            self.assertEqual(error.exception.code, 410)
            self.assertEqual(error.exception.headers["Cache-Control"], "no-store")
        self.author("publish", token, error="409", KEY="reuse")
        self.client("configure", "--offline")
        resolved = self.client("resolve-set", "--project", str(self.root), "--peer", pid)
        self.assertEqual(resolved["peers"][0]["version"], "1.1.0")
        self.assertFalse(resolved["issues"])
        self.assertNotIn(token, self.get("docs/core/references/author.md").decode())
