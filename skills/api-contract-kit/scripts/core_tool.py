"""Explicit, offline upgrade or restore. Run from outside the installed directory."""
import argparse
from contextlib import contextmanager
import os
from pathlib import Path
import shutil
import sys
import tempfile

sys.dont_write_bytecode = True
import manage as m


@contextmanager
def location(root):
    saved = m.ROOT, m.DATA, m.PROFILES
    m.ROOT, m.DATA, m.PROFILES = root, root / ".manager", root / "profiles"
    try:
        yield
    finally:
        m.ROOT, m.DATA, m.PROFILES = saved


def audit(root):
    for p in root.rglob("*"):
        m.need(not p.is_symlink() and (p.is_dir() or p.is_file()), "Unsafe installation")
    with location(root):
        v = (root / "VERSION").read_text().strip()
        manifest = m.local(root / "manifest.json")
        expected = m.core_inventory(manifest)
        for p in root.rglob("*"):
            rel = p.relative_to(root)
            if p.is_file() and rel.parts[0] not in ("profiles", ".manager"):
                m.need(rel.as_posix() in expected or rel.name == "manifest.json", "Unmanaged file " + str(rel))
        m.verify_installed(m.state(), v)
        return m.version(v)


def switch(source, backup, sha=None):
    root = m.ROOT
    m.need(root != Path.cwd() and root not in Path.cwd().parents, "Run outside installation")
    backup = backup.absolute()
    m.need(not backup.exists() and not backup.is_symlink() and backup.parent.is_dir()
           and root not in backup.resolve().parents and backup.parent.stat().st_dev == root.stat().st_dev,
           "Choose unused same-volume backup outside installation")
    m.need(not m.DATA.is_symlink(), "Unsafe state directory")
    with m.lock(), tempfile.TemporaryDirectory(dir=root.parent) as tmp:
        old = audit(root)
        target = Path(tmp) / m.NAME
        if sha is not None:
            m.need(source.stat().st_size <= m.MAX_SIZE, "Oversize core")
            blob = source.read_bytes()
            m.need(m.digest(blob) == sha.lower(),
                   "Core digest mismatch")
            _, files = m.unpack_core(blob)
            for name, data in files.items():
                p = target / name
                p.parent.mkdir(exist_ok=True, parents=True)
                with p.open("xb") as f:
                    f.write(data)
            m.need(audit(target)>old, "Upgrade requires newer core")
            for folder in (m.DATA, m.PROFILES):
                if folder.exists():
                    shutil.copytree(folder, target/folder.name, ignore=shutil.ignore_patterns("busy") if folder==m.DATA else None)
        else:
            m.need(not source.is_symlink() and source.resolve()!=root and root not in source.resolve().parents
                   and not (source/".manager/busy").exists(), "Invalid restore source")
            m.need(source.resolve() not in root.parents, "Backup contains active installation")
            audit(source.resolve())
            shutil.copytree(source, target)
        new = audit(target)
        # Keep both trees locked during the two same-volume renames.
        (target/".manager/busy").mkdir(parents=True)
        os.rename(root, backup)
        try:
            os.rename(target, root)
        except BaseException:
            os.rename(backup, root)
            raise
        (backup/".manager/busy").rmdir()
        print("Activated", ".".join(map(str,new)), "backup", backup)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    cmds = p.add_subparsers(dest="cmd",required=True)
    for cmd in ("upgrade","restore"):
        c = cmds.add_parser(cmd)
        c.add_argument("source",type=Path)
        c.add_argument("--backup",required=True,type=Path)
        if cmd == "upgrade":
            c.add_argument("--sha256",required=True)
    args = p.parse_args()
    if not (m.ROOT / "manifest.json").is_file():
        p.error("请从安装目录以外调用已解压核心中的 core_tool.py，源码目录不支持升级或恢复")
    switch(args.source,args.backup,getattr(args,"sha256",None))
