"""Run the local release checks without installing into the user's host or publishing."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from zipfile import BadZipFile

ROOT = Path(__file__).resolve().parents[1]
HISTORICAL_CLIENT = "1.4.0"


def verify_baseline(record, archive):
    from release_tool import verify_record
    _, files = verify_record(record, archive)
    registry = json.loads(files["registry.json"])
    if HISTORICAL_CLIENT not in registry["core"]["versions"]:
        raise ValueError(f"历史兼容回归需要包含原始核心 {HISTORICAL_CLIENT} 的可信站点 ZIP")


def chrome():
    candidates = [os.environ.get("CHROME_BIN"), "google-chrome", "chromium", "chromium-browser",
                  "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                  "/Applications/Chromium.app/Contents/MacOS/Chromium"]
    for name in candidates:
        if name and shutil.which(name):
            return shutil.which(name)
    raise SystemExit("完整验收需要 Chrome 或 Chromium。请通过 CHROME_BIN 指定可执行文件。")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser", help="Chrome 或 Chromium 可执行文件，默认自动定位")
    parser.add_argument("--module", choices=("skill", "server", "site", "profile", "all"), default="all")
    parser.add_argument("--record", type=Path, help="历史兼容验收使用的可信记录")
    parser.add_argument("--archive", type=Path, help="与记录对应的原始站点 ZIP")
    args = parser.parse_args()
    if bool(args.record) != bool(args.archive) or (args.record and args.module != "all"):
        parser.error("完整验收才可同时指定 --record 与 --archive")
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    for key in ("ACK_HEADLESS", "ACK_BASELINE_RECORD", "ACK_BASELINE_ZIP", "ACK_ACCEPTANCE_BROWSER"):
        env.pop(key, None)
    if args.record:
        env.update(ACK_BASELINE_RECORD=str(args.record.resolve()), ACK_BASELINE_ZIP=str(args.archive.resolve()))
        if not args.record.is_file() or not args.archive.is_file():
            parser.error("缺少可信记录或原始站点 ZIP")
        try:
            verify_baseline(args.record, args.archive)
        except (ValueError, OSError, KeyError, TypeError, BadZipFile) as exc:
            parser.error(f"历史基线校验失败。{exc}")

    def tests(folder, pattern="test_*.py"):
        print("运行", folder, pattern, flush=True)
        subprocess.run([sys.executable, "-B", "-m", "unittest", "discover", "-s", folder, "-p", pattern],
                       cwd=ROOT, env=env, check=True)

    if args.module in ("site", "all"):
        for name in ("node", "pnpm"):
            if not shutil.which(name):
                raise SystemExit("缺少本地验收工具：" + name)
        if args.module == "all":
            node = subprocess.check_output(["node", "-p", "process.versions.node"], text=True).strip()
            if tuple(map(int, node.split(".")[:2])) < (22, 12):
                raise SystemExit("完整验收需要 Node.js 22.12+，当前版本 " + node)
            browser = args.browser or chrome()
            if not shutil.which(browser):
                raise SystemExit("浏览器不可执行，请检查 --browser")
            env["ACK_ACCEPTANCE_BROWSER"] = browser
        subprocess.run(["pnpm", "--dir", "site", "build"], cwd=ROOT, env=env, check=True)
        tests("site/tests")
    if args.module in ("skill", "all"):
        import check_docs
        import package_skill as pkg
        check_docs.source()
        with tempfile.TemporaryDirectory() as tmp:
            archive = pkg.build(Path(tmp), "", pkg.common)
            check_docs.archive(archive)
            pkg.manage.unpack_core(archive.read_bytes())
            published = pkg.out / pkg.version / archive.name
            if published.exists():
                pkg.manage.need(archive.read_bytes() == published.read_bytes(), "同版本核心包内容不同")
        tests("tests")
    if args.module == "profile":
        tests("tests", "test_docs.py")
        tests("server/tests", "test_disclosure.py")
    if args.module in ("server", "all"):
        if args.module == "server":
            env["ACK_HEADLESS"] = "1"
        tests("server/tests")
    if args.module == "all":
        print("已完成作者流程和浏览器验收。" + ("含原始客户端兼容回归。" if args.record else "未指定历史基线。"))
    print("本地验收通过", args.module)


if __name__ == "__main__":
    main()
