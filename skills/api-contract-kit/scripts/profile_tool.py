"""Local, declarative Profile scaffolding and deterministic packaging."""
import argparse
import json
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True
import manage as m


from ack_contract import SOURCE_FILES, feature_summary, archive, check_disclosure


def init(path, key, title):
    m.need(m.ident(key) not in ("generic", "core") and title.strip(), "Invalid identity")
    meta = dict(schemaVersion=1, id=key, name=title, version="1.0.0", entry="PROFILE.md",
                compatibleCore=">=1.2.0 <2.0.0", changes=["初始版本"])
    path.mkdir(parents=True, exist_ok=False)
    (path / "profile.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf8")
    (path / "PROFILE.md").write_text(
        "# " + title + "\n\n## 特性\n\n[TODO] 用一句话说明项目场景和可核查的规则。\n\n"
        "## 适用范围\n\n[TODO] 确认范围、依据与适用版本。\n\n"
        "共同规则见 [契约约定](contract-conventions.md)，消费方读取 [消费规则](consumer.md)，"
        "提供方读取 [提供规则](provider.md)。\n\n"
        "来源见 [证据地图](evidence.md)，更新见 [维护说明](maintenance.md)，"
        "历史见 [修订记录](CHANGELOG.md)。\n",
        encoding="utf-8")
    (path / "CHANGELOG.md").write_text("# 1.0.0\n\n首次建立。\n", encoding="utf-8")
    topics = {
        "contract-conventions.md": ("契约约定", "填写双端共同规则、依据及例外，不复制核心规范。"),
        "consumer.md": ("消费方规则", "填写需求提取、消费审查与接入差异，不适用时说明原因。"),
        "provider.md": ("提供方规则", "填写契约编写、覆盖审查与证据边界，不适用时说明原因。"),
        "evidence.md": ("证据地图", "填写来源路径、符号、基线、冲突及证据缺口。"),
        "maintenance.md": ("维护说明", "填写项目更新触发、复核责任及采用边界，通用流程引用核心说明。"),
    }
    for name, (heading, instruction) in topics.items():
        (path / name).write_text("# " + heading + "\n\n[TODO] " + instruction + "\n", encoding="utf-8")


def validate(path, core=None):
    m.need(not path.is_symlink(), "Refuse linked directory")
    files = {}
    for p in path.iterdir():
        m.need(p.is_file() and not p.is_symlink() and p.stat().st_size <= m.MAX_SIZE
               and len(files) < m.MAX_FILES, "Top-level regular files only")
        files[p.name] = p.read_bytes()
    return validate_files(files, core), files


def validate_files(files, core=None):
    m.need(set(SOURCE_FILES) <= files.keys(), "缺少 Profile 基础文件")
    check_disclosure(files)
    meta = m.decode(files["profile.json"])
    core = core or (m.ROOT / "VERSION").read_text().strip()
    m.validate_profile(files, meta["id"], meta["version"], core)
    feature_summary(files["PROFILE.md"])
    return meta


def package(path, out):
    meta, files = validate(path)
    key, version = meta["id"], meta["version"]
    dest = out / key / version
    m.need(path.resolve() not in dest.resolve().parents and not dest.is_symlink(), "Unsafe output")
    data = archive(files)
    dest.parent.mkdir(parents=True, exist_ok=True)
    name = f"{key}-{version}.zip"
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        stage = Path(tmp) / "release"
        stage.mkdir()
        (stage / name).write_bytes(data)
        (stage / "SHA256SUMS").write_bytes(f"{m.digest(data)}  {name}\n".encode())
        (stage / "validation-report.md").write_text(
            f"# {key} {version}\n\n结构、兼容性、相对引用与压缩回读通过，共 {len(files)} 个文件。"
            "仍需人工确认业务事实、脱敏、规则冲突与双端演练。\n", encoding="utf-8")
        m.need(not dest.exists(), "Version already exists")
        stage.rename(dest)
    return dest


def main():
    parser = argparse.ArgumentParser()
    cmds = parser.add_subparsers(dest="cmd", required=True)
    for cmd in ("init", "validate", "package"):
        p = cmds.add_parser(cmd)
        p.add_argument("path", type=Path)
        if cmd == "init":
            p.add_argument("--id", required=True)
            p.add_argument("--name", required=True)
        if cmd == "package":
            p.add_argument("--out", type=Path, required=True)
    a = parser.parse_args()
    try:
        if a.cmd == "init":
            init(a.path, a.id, a.name)
            print("Draft:", a.path)
        elif a.cmd == "validate":
            print(json.dumps(validate(a.path)[0], ensure_ascii=False))
        else:
            print(package(a.path, a.out))
    except (ValueError, OSError, KeyError, TypeError) as e:
        parser.exit(1, str(e) + "\n")


if __name__ == "__main__":
    main()
