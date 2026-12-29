"""Exercise packaged scripts in disposable installations against a loopback mirror."""
import functools
import hashlib
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from threading import Thread
import unittest
from fixtures import create_profile
from unittest.mock import patch
from zipfile import ZipFile, ZipInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import package_skill as pkg
PROFILE = "fiction-ui"
from package_skill import manage as m


def invoke(root, *args, ok=True):
    run = subprocess.run([sys.executable, "-B", *map(str, args)], cwd=root,
                         env={k:v for k,v in os.environ.items() if k != "CI"},
                         capture_output=True, text=True, timeout=15)
    if ok != (run.returncode == 0):
        raise AssertionError((args, run.stdout, run.stderr))
    return run.stdout if ok else run.stderr


def write(path, data):
    path.write_text(json.dumps(data), encoding="utf-8")


class Handler(SimpleHTTPRequestHandler):
    hits = 0

    def log_message(self, *args):
        pass

    def do_GET(self):
        Handler.hits += 1
        if self.path.startswith("/redirect"):
            self.send_response(302)
            self.send_header("Location", "/registry.json")
            self.end_headers()
        else:
            super().do_GET()


class Distribution(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        root = cls.root = Path(temp.name)
        for item in ("scripts", "skills"):
            shutil.copytree(pkg.root / item, root / item)
        invoke(root, "scripts/package_skill.py")
        cls.profile = create_profile(root / "profiles" / PROFILE, PROFILE)
        create_profile(root / "profiles/fiction-api", "fiction-api")
        cls.first = Path(invoke(root, "scripts/build_site.py","--initial","--profile-dir", cls.profile).strip())
        meta = m.local(cls.profile / "profile.json")
        cls.old = meta["version"]
        major, minor, fix = m.version(cls.old)
        cls.new = f"{major}.{minor}.{fix+1}"
        meta["version"] = cls.new
        write(cls.profile / "profile.json", meta)
        cls.latest = Path(invoke(root, "scripts/build_site.py", "--previous", cls.first,"--profile-dir",cls.profile).strip())
        cls.registry = m.local(cls.latest / "registry.json")
        cls.group = cls.registry["profiles"][PROFILE]["versions"]
        cls.remote = "http://127.0.0.1"
        srv = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Handler, directory=str(cls.latest)))
        cls.remote += ":" + str(srv.server_port) + "/registry.json"
        Thread(target=srv.serve_forever, daemon=True).start()
        cls.addClassCleanup(srv.server_close)
        cls.addClassCleanup(srv.shutdown)

    def setUp(self):
        self.work = Path(tempfile.mkdtemp(dir=self.root))
        self.app = self.extract("initial")
        self.mirror()
        self.call("install", PROFILE, "--version", self.old)

    def extract(self, key):
        with ZipFile(self.latest / self.registry["core"]["versions"][pkg.version]["url"]) as z:
            z.extractall(self.work / key)
        return self.work / key / pkg.name

    def call(self, *args, ok=True):
        result = invoke(self.app, "scripts/manage.py", *args, ok=ok)
        return json.loads(result) if ok else result

    def mirror(self, *flags):
        self.call("configure", "--registry", self.remote, "--allow-http", *flags)

    def test_isolation_and_no_auto_by_default(self):
        self.assertEqual(self.call("doctor")["profiles"], [PROFILE])
        self.assertEqual(self.call("resolve")["mode"], "generic")
        self.assertFalse(self.call("status")["config"]["autoCheck"])
        self.call("configure", "--http",ok=False)
        self.app = self.extract("core")
        self.assertFalse(self.call("status")["config"])
        self.assertIn("skipped", self.call("check", "--auto"))
        self.assertFalse((self.app / ".manager").exists())
        self.call("resolve", "--profile", PROFILE, ok=False)

    def test_update_pin_supplement_rollback(self):
        self.mirror()
        self.assertTrue(self.call("check")["profiles"][PROFILE]["update"])
        self.assertEqual(self.call("update", PROFILE)["active"], self.new)
        (self.work / "more.md").write_text("Hello")
        write(self.work / ".api-contract-kit.json", {"schemaVersion":1,"profile":PROFILE,
              "profileVersion":self.old,"supplement":"more.md"})
        self.assertEqual(self.call("check","--project",self.work)["projectPin"],self.old)
        result = self.call("resolve", "--project", self.work)
        self.assertEqual((result["version"],result["supplement"]), (self.old,"more.md"))
        self.call("resolve","--project",self.work,"--version",self.new,ok=False)
        self.assertEqual(self.call("rollback",PROFILE)["active"], self.old)
        self.assertEqual(self.call("use",PROFILE,self.new)["active"], self.new)
        self.call("doctor")

    def test_auto_period_and_offline(self):
        self.mirror("--auto")
        hits = Handler.hits
        self.call("check","--auto")
        self.assertIn("skipped", self.call("check","--auto"))
        self.assertEqual(Handler.hits, hits+1)
        self.call("configure","--offline")
        self.assertIn("skipped", self.call("check","--auto"))
        self.call("check",ok=False)
        self.call("doctor")

    def test_offline_import(self):
        self.app = self.extract("core")
        item = self.group[self.old]
        arg = ("import",self.latest/item["url"],"--sha256")
        self.call(*arg,"0"*64,ok=False)
        self.call(*arg,item["sha256"])
        self.assertEqual(self.call("doctor")["profiles"], [PROFILE])
        self.mirror()
        self.call("update", PROFILE,ok=False)
        self.assertEqual(self.call("check")["profiles"][PROFILE]["status"], "local")
        self.assertIn("来源不同", self.call("install", PROFILE, "--keep-active", ok=False))

    def test_clean_install_and_precise_version(self):
        self.app = self.extract("core")
        self.mirror()
        self.assertIn(PROFILE,self.call("list","--remote"))
        self.assertEqual(self.call("install",PROFILE,"--version",self.old)["active"],self.old)
        self.assertEqual(self.call("update",PROFILE)["active"],self.new)

    def test_migrate_source_checks_all_versions_and_preserves_project_binding(self):
        self.call("update", PROFILE)
        binding = self.work / ".api-contract-kit.json"
        write(binding, {"schemaVersion": 1, "profile": PROFILE, "profileVersion": self.old})
        old_binding = binding.read_bytes()
        state = self.app / ".manager/state.json"
        before = state.read_bytes()
        mirror = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Handler, directory=str(self.latest)))
        self.addCleanup(mirror.server_close)
        Thread(target=mirror.serve_forever, daemon=True).start()
        self.addCleanup(mirror.shutdown)
        target = f"http://127.0.0.1:{mirror.server_port}/registry.json"
        checksum = m.digest((self.latest / "registry.json").read_bytes())
        args = ("migrate-source", "--source", self.remote, "--registry", target,
                "--allow-http", "--registry-sha256", checksum)
        preview = self.call(*args)
        self.assertFalse(preview["applied"])
        self.assertEqual(len(preview["versions"]), 2)
        self.assertEqual(state.read_bytes(), before)
        self.call(*args[:-1], "0" * 64, "--apply", ok=False)
        self.assertEqual(state.read_bytes(), before)
        with tempfile.TemporaryDirectory() as folder:
            copy = Path(folder) / "registry"
            shutil.copytree(self.latest, copy)
            (copy / self.group[self.old]["url"]).write_bytes(b"changed")
            other = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Handler, directory=str(copy)))
            self.addCleanup(other.server_close)
            Thread(target=other.serve_forever, daemon=True).start()
            self.addCleanup(other.shutdown)
            bad = f"http://127.0.0.1:{other.server_port}/registry.json"
            self.call(*(bad if arg == target else arg for arg in args), "--apply", ok=False)
            self.assertEqual(state.read_bytes(), before)
        self.assertTrue(self.call(*args, "--apply")["applied"])
        result = self.call("resolve", "--project", self.work)
        self.assertEqual((result["version"], result["source"]), (self.old, target))
        self.assertEqual(binding.read_bytes(), old_binding)
        self.assertEqual(self.call("status")["config"]["registry"], target)
        self.assertEqual(self.call("check")["profiles"][PROFILE]["active"], self.new)
        self.call("configure", "--offline")
        self.assertEqual(self.call("status")["config"], {"autoCheck": False})

    def test_registry_sources_are_isolated(self):
        before = self.call("status")["profiles"]
        self.call("configure", "--registry", self.remote.replace("/registry.json", "/./registry.json"), "--allow-http")
        self.assertEqual(self.call("check")["profiles"][PROFILE]["status"], "different source")
        for cmd in ("install", "update"):
            self.assertIn("来源不同", self.call(cmd, PROFILE, ok=False))
        self.assertEqual(self.call("status")["profiles"], before)
        self.assertEqual(self.call("resolve", "--profile", PROFILE)["source"], self.remote)

    def test_declared_and_conflicting_profiles(self):
        (self.work/"AGENTS.md").write_text("api-contract-kit-profile: "+PROFILE)
        self.assertEqual(self.call("resolve","--project",self.work)["profile"],PROFILE)
        (self.work/"CLAUDE.md").write_text("api-contract-kit-profile: other")
        self.call("resolve","--project",self.work,ok=False)
        write(self.work/".api-contract-kit.json",{"schemaVersion":1,"profile":PROFILE,
                                               "supplement":"../x.md"})
        self.call("resolve","--project",self.work,ok=False)

    def test_selection_is_optional_and_offline(self):
        binding = self.work / ".api-contract-kit.json"
        cmd = ("resolve-set", "--project", self.work)
        write(binding, {"schemaVersion": 2})
        self.assertEqual(self.call(*cmd), {"core": pkg.version, "primary": None, "peers": [],
                                          "supplement": None, "issues": []})
        (self.work / "AGENTS.md").write_text("api-contract-kit-profile: missing")
        write(binding, {"schemaVersion": 2, "peers": [{"id": PROFILE}]})
        self.assertIsNone(self.call(*cmd)["primary"])
        write(binding, {"schemaVersion": 2, "primary": {"id": "missing"},
                        "peers": [{"id": PROFILE}, {"id": "unused"}]})
        before = binding.read_bytes()
        hits = Handler.hits
        plan = self.call(*cmd, "--plan")
        self.assertEqual(plan["primary"]["id"], "missing")
        self.assertEqual(len(plan["peers"]), 2)
        result = self.call(*cmd, "--peer", PROFILE)
        self.assertIsNone(result["primary"])
        self.assertEqual(result["peers"][0]["version"], self.old)
        self.assertEqual(result["issues"], [])
        self.assertEqual(self.call(*cmd, "--generic")["peers"], [])
        self.assertEqual(hits, Handler.hits)
        self.assertEqual(binding.read_bytes(), before)
        self.assertIn("resolve-set", self.call("resolve", "--project", self.work, ok=False))

    def test_project_defined_supplement_and_deprecation(self):
        path = self.work / ".api-contract-kit.json"
        local = self.work / "team" / "rules" / "service-notes.md"
        local.parent.mkdir(parents=True)
        local.write_text("Project rules", encoding="utf8")
        relative = local.relative_to(self.work).as_posix()
        write(path, {"schemaVersion": 2, "supplement": relative})
        cmd = ("resolve-set", "--project", self.work)
        self.assertEqual(self.call(*cmd)["supplement"], relative)
        self.assertIsNone(self.call(*cmd, "--generic")["supplement"])
        local.unlink()
        self.assertEqual(self.call(*cmd, "--plan")["supplement"], relative)
        write(path, {"schemaVersion": 2, "supplement": relative, "peers": [{"id": PROFILE}]})
        run = subprocess.run([sys.executable, "-B", "scripts/manage.py", *map(str, cmd),
                              "--peer", PROFILE], cwd=self.app, capture_output=True)
        self.assertEqual(run.returncode, 1)
        result = json.loads(run.stdout)
        self.assertIsNone(result["supplement"])
        self.assertEqual(result["issues"][0]["field"], "supplement")
        self.assertEqual(result["issues"][0]["path"], relative)
        self.assertEqual(result["peers"][0]["version"], self.old)
        self.assertIn("entry", result["peers"][0])
        self.assertEqual(self.call(*cmd, "--generic")["issues"], [])
        registry = self.latest / "registry.json"
        self.addCleanup(registry.write_bytes, registry.read_bytes())
        remote = m.local(registry)
        remote["profiles"][PROFILE]["status"] = "deprecated"
        write(registry, remote)
        self.assertEqual(self.call("check")["profiles"][PROFILE]["status"], "deprecated")
        self.assertEqual(self.call("install", PROFILE)["version"], self.new)

    def test_combined_selection_and_partial_failure(self):
        self.call("install", PROFILE, "--version", self.new)
        other = self.root / "profiles" / "fiction-api"
        bundle = Path(invoke(self.work, self.app / "scripts/profile_tool.py", "package",
                             other, "--out", self.work / "out").strip())
        blob = next(bundle.glob("*.zip"))
        self.call("import", blob, "--sha256", m.digest(blob.read_bytes()))
        peer = m.local(other / "profile.json")["id"]
        config = {"schemaVersion": 2, "primary": {"id": PROFILE, "version": self.old},
                  "peers": [{"id": peer}, {"id": "missing"}]}
        write(self.work / ".api-contract-kit.json", config)
        cmd = ("resolve-set", "--project", self.work)
        self.assertEqual(self.call(*cmd)["peers"], [])
        result = self.call(*cmd, "--primary", PROFILE, "--peer", peer)
        self.assertEqual(result["primary"]["version"], self.old)
        self.assertTrue(result["primary"]["pinned"])
        self.assertEqual(result["peers"][0]["id"], peer)
        self.assertFalse(result["peers"][0]["pinned"])
        self.assertEqual(len(result["peers"][0]["hash"]), 64)
        self.assertEqual(self.call("check", "--project", self.work)["peerWarnings"],
                         {"missing": "项目配置未安装"})
        for bad in ("missing", PROFILE + "@" + self.new):
            run = subprocess.run([sys.executable, "-B", "scripts/manage.py", *map(str, cmd),
                                  "--peer", bad, "--peer", peer], cwd=self.app, capture_output=True)
            self.assertNotEqual(run.returncode, 0)
            report = json.loads(run.stdout)
            self.assertEqual(len(report["issues"]), 1)
            self.assertNotIn("entry", report["peers"][0])
            self.assertEqual(report["peers"][1], result["peers"][0])

    def test_invalid_set_and_legacy_binding(self):
        path = self.work / ".api-contract-kit.json"
        cmd = ("resolve-set", "--project", self.work)
        write(path, {"schemaVersion": 1, "profile": PROFILE, "profileVersion": self.old})
        self.assertEqual(self.call(*cmd)["primary"]["version"], self.old)
        for fields in ({"primary": None}, {"peers": "bad"}, {"peers": [{"id": "core"}]},
                       {"primary": {"id": PROFILE}, "peers": [{"id": PROFILE}]},
                       {"peers": [{"id": "a", "version": "1.0"}]}, {"supplement": "../outside.md"}):
            write(path, {"schemaVersion": 2, **fields})
            self.call(*cmd, "--plan", ok=False)
        write(path, {"schemaVersion": 2})
        for flags in (("--primary", "x", "--primary", "y"), ("--peer", "x", "--peer", "x"),
                      ("--plan", "--peer", "x"), ("--generic", "--primary", "x")):
            self.call(*cmd, *flags, ok=False)

    def test_core_entry_required_even_if_removed_from_inventory(self):
        manifest = self.app / "manifest.json"
        data = m.local(manifest)
        del data["files"]["SKILL.md"]
        write(manifest, data)
        (self.app / "SKILL.md").unlink()
        for args in (("doctor",), ("resolve-set", "--generic"), ("resolve-set", "--plan")):
            self.assertIn("核心入口缺失", self.call(*args, ok=False))

    def test_task_pin_survives_active_switch(self):
        cmd = ("resolve-set", "--project", self.work)
        before = self.call(*cmd, "--primary", PROFILE)["primary"]
        self.call("install", PROFILE, "--version", self.new)
        self.assertEqual(self.call(*cmd, "--primary", PROFILE)["primary"]["version"], self.new)
        pinned = self.call(*cmd, "--primary", PROFILE + "@" + before["version"])["primary"]
        self.assertEqual(pinned["hash"], before["hash"])
        self.assertEqual(pinned["entry"], before["entry"])

    def test_mutation_and_mutex(self):
        self.mirror()
        f = self.app/"profiles"/PROFILE/self.old/"PROFILE.md"
        f.write_text("local")
        self.call("doctor",ok=False)
        self.call("update",PROFILE,ok=False)
        self.assertEqual(f.read_text(),"local")
        (self.app/".manager/busy").mkdir()
        self.call("configure","--offline",ok=False)
        self.assertEqual(self.call("status")["config"]["registry"], self.remote)

    def test_wrong_digest_and_incompatible(self):
        self.mirror()
        path = self.latest/"registry.json"
        original = path.read_bytes()
        self.addCleanup(path.write_bytes,original)
        doc = json.loads(original)
        item = doc["profiles"][PROFILE]["versions"][self.new]
        item["sha256"]="f"*64
        write(path,doc)
        self.call("update",PROFILE,ok=False)
        self.assertEqual(self.call("list")[PROFILE]["active"],self.old)
        item["compatibleCore"]=">=9.0.0 <10.0.0"
        write(path,doc)
        self.assertFalse(self.call("check")["profiles"][PROFILE]["update"])
        self.call("install",PROFILE,"--version",self.new,ok=False)
        item["url"]="https://other.invalid/file.zip"
        write(path,doc)
        self.call("check",ok=False)

    def test_no_http_fallback_or_redirect(self):
        self.call("configure","--registry",self.remote,ok=False)
        self.call("configure","--registry",self.remote.replace("/registry","/redirect/registry"),
                  "--allow-http")
        hits = Handler.hits
        self.call("check",ok=False)
        self.assertEqual(Handler.hits,hits+1)

    def test_archive_boundaries(self):
        for f in ("../file.md","dir/file.md","link.md","run.py","big.md"):
            blob=io.BytesIO()
            with ZipFile(blob,"w") as z:
                info=ZipInfo(f)
                if f=="link.md":
                    info.external_attr=0o120777<<16
                z.writestr(info,b"x"*(m.MAX_SIZE+1 if f=="big.md" else 1))
            with self.assertRaises(ValueError):
                m.validate_profile(m.unpack(blob.getvalue()),PROFILE,self.old,pkg.version)

    def test_rollback_failed_state_write(self):
        folder = self.app / ".manager"
        folder.mkdir(exist_ok=True)
        with patch.multiple(m,ROOT=self.app,DATA=folder,PROFILES=self.app/"profiles"), \
             patch.object(m,"save",side_effect=OSError("fixture")):
            files=m.unpack((self.latest/self.group[self.new]["url"]).read_bytes())
            with self.assertRaises(OSError):
                m.install(m.state(),pkg.version,files,PROFILE,self.new,self.remote,True)
            self.assertFalse((m.PROFILES/PROFILE/self.new).exists())
            self.assertEqual(m.state()["profiles"][PROFILE]["active"],self.old)

    def test_builder_and_multi_profile(self):
        tool = self.app / "scripts/profile_tool.py"
        src = self.work / "source"
        invoke(self.work, tool,"init",src,"--id","fiction","--name","Example")
        invoke(self.work, tool,"validate",src,ok=False)
        self.assertEqual({p.name for p in src.iterdir()}, {
            "profile.json", "PROFILE.md", "CHANGELOG.md", "contract-conventions.md",
            "consumer.md", "provider.md", "evidence.md", "maintenance.md"})
        for name in ("PROFILE.md", "contract-conventions.md", "consumer.md", "provider.md",
                     "evidence.md", "maintenance.md"):
            (src/name).write_text("# Rules\n\nReviewed fictional example.\n")
        invoke(self.work, tool,"validate",src,ok=False)
        (src/"PROFILE.md").write_text("# Rules\n\n## 特性\n\nVerify order fields and access rules.\n")
        (src/"hook.py").write_text("ignored")
        invoke(self.work, tool,"validate",src,ok=False)
        (src/"hook.py").unlink()
        invoke(self.work, tool,"validate",src)
        cmd = (tool,"package",src,"--out", self.work/"out")
        result = Path(invoke(self.work,*cmd).strip())
        invoke(self.work,*cmd,ok=False)
        blob = result / "fiction-1.0.0.zip"
        self.call("import",blob,"--sha256",m.digest(blob.read_bytes()))
        self.assertEqual(self.call("doctor")["profiles"],sorted([PROFILE,"fiction"]))
        self.assertEqual(self.call("resolve","--profile","fiction")["version"],"1.0.0")
        write(self.work/".api-contract-docs.json",dict(schemaVersion=1,profile=PROFILE))
        self.assertEqual(self.call("resolve","--project",self.work)["profile"],PROFILE)
        write(self.work/".api-contract-kit.json",dict(schemaVersion=1,profile="fiction"))
        self.call("resolve","--project",self.work,ok=False)
        cmd = ("scripts/build_site.py", "--previous", self.latest, "--profile-zip", blob, "--sha256")
        invoke(self.root, *cmd, "0" * 64, ok=False)
        site = Path(invoke(self.root, *cmd, m.digest(blob.read_bytes())).strip())
        self.assertEqual(set(m.local(site/"registry.json")["profiles"]),{PROFILE,"fiction"})
        self.assertEqual(blob.read_bytes(),(site/"profiles/fiction/1.0.0"/blob.name).read_bytes())

    def test_upgrade_restore(self):
        tool=self.app/"scripts/core_tool.py"
        original=self.call("status")
        with ZipFile(self.latest/self.registry["core"]["versions"][pkg.version]["url"]) as z:
            files={n:z.read(n) for n in z.namelist()}
        future=pkg.version.rsplit(".",1)[0]+"."+str(m.version(pkg.version)[2]+1)
        manifest=json.loads(files[pkg.name+"/manifest.json"])
        for rel in ("VERSION","SKILL.md"):
            key=pkg.name+"/"+rel
            files[key]=files[key].replace(pkg.version.encode(),future.encode())
            manifest["files"][rel]=m.digest(files[key])
        files[pkg.name+"/manifest.json"]=json.dumps(manifest).encode()
        archive=self.work/"new.zip"
        with ZipFile(archive,"w") as z:
            for n,data in files.items():
                z.writestr(n,data)
        backup=self.work/"prior"
        cmd=(tool,"upgrade",archive,"--backup",backup,"--sha256")
        invoke(self.work,*cmd,"0"*64,ok=False)
        self.assertFalse(backup.exists())
        invoke(self.work,*cmd,m.digest(archive.read_bytes()))
        self.assertEqual(self.call("doctor")["core"],future)
        self.assertEqual(self.call("status")["profiles"],original["profiles"])
        invoke(self.work,tool,"restore",backup,"--backup",self.work/"second")
        self.assertEqual(self.call("status"),original)
        self.call("doctor")

    def test_site_archive_and_repeat(self):
        output = self.root / "dist" / f"{pkg.name}-site-{pkg.version}-{PROFILE}-{self.new}.zip"
        before = output.read_bytes()
        with ZipFile(output) as archive:
            for member in archive.infolist():
                self.assertTrue(member.filename.startswith(pkg.name + "/"))
                self.assertEqual(member.external_attr >> 16, 0o40755 if member.is_dir() else 0o100644)
                if not member.is_dir():
                    self.assertEqual(archive.read(member), (self.latest.parent / member.filename).read_bytes())
        invoke(self.root,"scripts/build_site.py","--previous",self.first,"--profile-dir",self.profile)
        self.assertEqual(output.read_bytes(),before)
        invoke(self.root,"scripts/build_site.py",ok=False)

    def test_archive_replacement_keeps_pin(self):
        # The service used by other cases must stay unchanged.
        replacement = self.work/"moves.json"
        write(replacement,{PROFILE:{"replacement":"missing","reason":"fixture"}})
        cmd = ("scripts/build_site.py","--previous",self.latest,"--replacements",replacement)
        invoke(self.root,*cmd,ok=False)
        source = self.work/"renamed"
        shutil.copytree(self.profile,source)
        meta=m.local(source/"profile.json")
        meta.update(id="renamed")
        write(source/"profile.json",meta)
        write(replacement,{PROFILE:{"replacement":"renamed","reason":"fixture"}})
        target=Path(invoke(self.root,*cmd,"--profile-dir",source).strip())
        data=m.local(target/"registry.json")
        self.assertIn(PROFILE,data["archivedProfiles"])
        self.assertNotIn(PROFILE,data["profiles"])
        self.assertTrue((target/self.group[self.old]["url"]).is_file())
        path=self.latest/"registry.json"
        self.addCleanup(path.write_bytes,path.read_bytes())
        write(path,data)
        write(self.work/".api-contract-kit.json",dict(schemaVersion=1,profile=PROFILE,profileVersion=self.old))
        result=self.call("check","--project",self.work)
        self.assertEqual(result["profiles"][PROFILE]["replacement"],"renamed")
        self.assertIn("renamed",self.call("update",PROFILE,ok=False))
        self.assertEqual(self.call("resolve","--project",self.work)["version"],self.old)

    def test_core_without_profile(self):
        target=Path(invoke(self.root,"scripts/build_site.py","--previous",self.latest).strip())
        self.assertEqual(m.local(target/"registry.json"),self.registry)

    def test_registry_presentation_order_preserves_history(self):
        import build_site
        metadata = {"url": "profiles/example/1.0.0/example.zip", "sha256": "a" * 64,
                    "changes": ["说明"], "compatibleCore": ">=1.2.0 <2.0.0", "name": "示例"}
        group = {"versions": {"1.0.0": metadata, "1.2.0": metadata}, "latest": "1.2.0"}
        raw = {"archivedProfiles": {"old": group}, "replacements": {
            "old": {"reason": "更名", "replacement": "example"}}, "profiles": {"example": group},
            "core": group, "name": "api-contract-kit", "schemaVersion": 1}
        ordered = build_site.ordered_registry(raw)
        self.assertEqual(list(ordered), ["schemaVersion", "name", "core", "profiles",
                                        "replacements", "archivedProfiles"])
        self.assertEqual(list(ordered["core"]["versions"]), ["1.2.0", "1.0.0"])
        self.assertEqual(list(ordered["profiles"]["example"]["versions"]["1.0.0"]),
                         ["name", "compatibleCore", "changes", "url", "sha256"])
        self.assertEqual(ordered, raw)
        self.assertEqual(list(ordered["replacements"]["old"]), ["replacement", "reason"])
        emitted = json.loads((self.latest / "registry.json").read_text())
        self.assertEqual(list(emitted), ["schemaVersion", "name", "core", "profiles"])
        self.assertEqual(emitted, self.registry)

    def test_registry_history_and_same_version_collision(self):
        self.assertEqual(set(self.group),{self.old,self.new})
        self.assertNotIn("bundle",self.registry)
        custom=self.work/"copy"
        shutil.copytree(self.profile,custom)
        (custom/"PROFILE.md").write_text("different")
        invoke(self.root,"scripts/build_site.py","--profile-dir",custom,"--previous",self.latest,ok=False)


if __name__=="__main__":
    unittest.main()
