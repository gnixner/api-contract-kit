"""Shared fixtures: temporary volumes, fictional core/profile material.

Everything here is fictional; verification uses only temporary directories and
the local core validation toolkit.
"""
import io
import os
import json
import sys
import tempfile
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED

sys.dont_write_bytecode = True
SERVER_DIR = str(Path(__file__).resolve().parents[1])
if SERVER_DIR not in sys.path:
    sys.path.insert(0, SERVER_DIR)

from registryd import ack_contract as contract
from registryd.engine import Engine  # noqa: E402
from registryd.util import digest  # noqa: E402
from registryd.volume import Volume  # noqa: E402

def frontend():
    directory = Path(SERVER_DIR).parent / "site"
    if os.getenv("ACK_HEADLESS") or not (directory / "dist/index.html").is_file():
        return None
    sys.path.insert(0, str(directory))
    from renderer import serve
    return serve


CORE_PREFIX = "api-contract-kit/"


def fictional_core_zip(version="1.0.0"):
    files = {"VERSION": version,
             "SKILL.md": f'---\nname: api-contract-kit\nmetadata:\n  version: "{version}"\n---\n# 虚构核心\n',
             "scripts/manage.py": "# 虚构管理工具\n",
             "scripts/core_tool.py": "# 虚构升级工具\n"}
    manifest = {"schemaVersion": 1,
                "files": {name: digest(content.encode("utf-8"))
                          for name, content in files.items()},
                "profiles": {}}
    stream = io.BytesIO()
    with ZipFile(stream, "w", ZIP_DEFLATED) as z:
        for name, content in files.items():
            z.writestr(CORE_PREFIX + name, content)
        z.writestr(CORE_PREFIX + "manifest.json",
                   json.dumps(manifest, ensure_ascii=False, indent=2))
    return stream.getvalue()


PROFILE_FILES = ("PROFILE.md", "CHANGELOG.md", "contract-conventions.md",
                 "consumer.md", "provider.md", "evidence.md", "maintenance.md")


def fictional_profile_files(pid, version, name="虚构示例", changes=None):
    meta = {"schemaVersion": 1, "id": pid, "name": name, "version": version,
            "entry": "PROFILE.md", "compatibleCore": ">=1.0.0 <2.0.0",
            "changes": changes if changes is not None else ["初始版本"]}
    files = {"profile.json": json.dumps(meta, ensure_ascii=False, indent=2).encode("utf-8")}
    headings = {"PROFILE.md": "范围", "CHANGELOG.md": "修订记录",
                "contract-conventions.md": "契约约定", "consumer.md": "消费方规则",
                "provider.md": "提供方规则", "evidence.md": "证据地图",
                "maintenance.md": "维护说明"}
    for name_i in PROFILE_FILES:
        files[name_i] = ("# %s\n\n虚构内容，仅供服务测试。\n" % headings[name_i]).encode("utf-8")
    files["PROFILE.md"] = "# 范围\n\n## 特性\n\n核对借阅记录、归还日期和逾期提醒。\n".encode()
    return files


def profile_zip(engine, pid, version, name="虚构示例", changes=None):
    files = fictional_profile_files(pid, version, name, changes)
    return contract.archive(files)


class VolumeCase:
    """An initialized temp volume with admin and fictional core 1.0.0."""

    def __init__(self, tmpdir):
        self.tmp = tempfile.TemporaryDirectory(dir=tmpdir)
        self.volume_path = str(Path(self.tmp.name) / "vol")
        Volume.init(self.volume_path)
        self.engine = Engine(self.volume_path).open()
        self.admin_account, self.admin_token_id, self.admin_plain = \
            self.engine.bootstrap_admin("管理员甲")
        self.admin = self.engine.authenticate(self.admin_plain)
        self.core_blob = fictional_core_zip()
        self.engine.core_upgrade(self.admin, self.core_blob)

    def invite(self, label="作者乙", make_admin=False):
        account, plain = self.engine.create_account(self.admin, label, make_admin=make_admin)
        return account, self.engine.authenticate(plain)

    def publish(self, actor, pid, version, name="虚构示例", idem_key=None, request_hash=None):
        blob = profile_zip(self.engine, pid, version, name)
        return self.engine.publish(actor, blob, idem_key=idem_key, request_hash=request_hash)

    def cleanup(self):
        self.engine.close()
        self.tmp.cleanup()
