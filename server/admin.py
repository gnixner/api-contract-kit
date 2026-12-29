"""Admin CLI for the registry volume. Runs offline against the mounted volume.

The CLI and the (phase-B) HTTP service are two front ends over the same Engine;
both take the cross-process write lock, so they can never publish concurrently.
Remote issuance displays the secret once on the private terminal, outside JSON output.
"""
import argparse
import getpass
import json
import sqlite3
from zipfile import BadZipFile
import sys
import warnings
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

from registryd import ack_credentials, backup, inspection, remote
from registryd.engine import Engine
from registryd.errors import EngineError
from registryd.util import digest
from registryd.volume import Volume


def print_json(doc):
    print(json.dumps(doc, ensure_ascii=False, indent=2))


def make_engine(args, require_core=True):
    engine = Engine(args.volume).open()
    if require_core:
        with engine.session() as (_, store):
            has_core = bool(store.list_core_versions())
        if not has_core:
            engine.close()
            raise EngineError("卷中尚无核心版本，先运行 core-upgrade 导入核心发行包")
    return engine


def cmd_init(args):
    if Volume(args.volume).path.joinpath("VOLUME_FORMAT").exists():
        raise EngineError("卷已初始化: %s" % args.volume)
    Volume.init(args.volume)
    engine = Engine(args.volume).open()
    try:
        account_id, _, plain = engine.bootstrap_admin(args.label or "admin",
                                                      account_id=args.admin_id)
        print_json({"volume": str(args.volume), "adminAccount": account_id})
        print("ADMIN_TOKEN=" + plain)
    finally:
        engine.close()


def cmd_inspect(args):
    try:
        owners = json.loads(args.owners.read_text(encoding="utf8")) if args.owners else None
        core = args.zip.read_bytes() if args.zip else None
        print_json(inspection.inspect_volume(args.volume, owners=owners, core=core))
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError, BadZipFile, RecursionError):
        raise EngineError("无法只读核验卷或输入材料，请核对版本、权限和文件") from None


def cmd_status(args):
    engine = make_engine(args, require_core=False)
    try:
        print_json(engine.status())
    finally:
        engine.close()


def _admin(engine, args):
    return engine.authenticate(getattr(args, "admin_token", None) or args.token)


def cmd_invite(args):
    engine = make_engine(args, require_core=False)
    try:
        account, plain = engine.create_account(_admin(engine, args), args.label,
                                               account_id=args.account_id,
                                               make_admin=args.admin)
        print_json({"account": account, "label": args.label, "admin": bool(args.admin)})
        print("TOKEN=" + plain)
    finally:
        engine.close()


def cmd_freeze(args):
    engine = make_engine(args, require_core=False)
    try:
        engine.set_account_status(_admin(engine, args), args.account,
                                  "frozen" if not args.unfreeze else "active")
        print_json({"account": args.account, "status": "active" if args.unfreeze else "frozen"})
    finally:
        engine.close()


def cmd_accounts(args):
    with make_engine(args, require_core=False) as engine:
        print_json(engine.accounts(_admin(engine, args)))


def cmd_tokens(args):
    with make_engine(args, require_core=False) as engine:
        print_json(engine.tokens(_admin(engine, args), args.account))


def cmd_issue(args):
    engine = make_engine(args, require_core=False)
    try:
        actor = _admin(engine, args) if args.admin_token else engine.authenticate(args.token)
        token_id, plain = engine.issue_token(actor, args.account, namespace=args.namespace,
                                             label=args.label or "")
        print_json({"tokenId": token_id, "account": args.account, "namespace": args.namespace})
        print("TOKEN=" + plain)
    finally:
        engine.close()


def cmd_revoke(args):
    engine = make_engine(args, require_core=False)
    try:
        actor = _admin(engine, args) if args.admin_token else engine.authenticate(args.token)
        engine.revoke_token(actor, args.token_id, reason=args.reason or "revoked")
        print_json({"revoked": args.token_id})
    finally:
        engine.close()


def cmd_import_site(args):
    with make_engine(args, require_core=False) as engine:
        owners = json.loads(Path(args.owners).read_text(encoding="utf8"))
        print_json(engine.import_site(_admin(engine, args), Path(args.record),
                                      Path(args.archive), owners))


def cmd_core_upgrade(args):
    engine = make_engine(args, require_core=False)
    try:
        blob = Path(args.zip).read_bytes()
        response = engine.core_upgrade(_admin(engine, args), blob,
                                       idem_key=args.idem_key,
                                       request_hash=args.request_hash)
        print_json(response)
    finally:
        engine.close()


def cmd_withdraw(args):
    with make_engine(args) as engine:
        print_json(engine.withdraw_version(_admin(engine, args), args.profile, args.version))


def cmd_takedown(args):
    engine = make_engine(args)
    try:
        response = engine.takedown(_admin(engine, args), args.profile,
                                   hard=args.hard, idem_key=args.idem_key,
                                   request_hash=args.request_hash)
        print_json(response)
    finally:
        engine.close()


def cmd_maintenance(args):
    with make_engine(args, require_core=False) as engine:
        print_json(engine.set_writes_paused(_admin(engine, args), args.command == "pause-writes"))


def cmd_export(args):
    volume = Volume(args.volume).require_initialized()
    manifest = backup.export_backup(volume, args.dest)
    if args.manifest:
        Path(args.manifest).write_bytes(backup.export_manifest_bytes(args.dest))
        print("MANIFEST=" + args.manifest)
    print_json(manifest)


def cmd_verify_export(args):
    print_json(backup.verify_export(args.dir, args.sha256))


def cmd_restore(args):
    if args.fork_site:
        if not args.admin_id or not args.sha256 or not (sys.stdin.isatty() and sys.stderr.isatty()):
            raise EngineError("独立恢复须在私有终端指定 --admin-id 和 --sha256")
    elif args.admin_id:
        raise EngineError("--admin-id 须配合 --fork-site")
    result = backup.restore_backup(args.dir, args.dest, args.sha256, fork_admin=args.admin_id)
    if args.fork_site:
        print("新管理员令牌仅显示一次：" + result.pop("token"), file=sys.stderr)
    print_json(result)


def cmd_recover(args):
    engine = make_engine(args, require_core=False)
    try:
        engine.recover()
        print_json({"recovered": True, "status": engine.status()})
    finally:
        engine.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--volume", help="本地数据卷目录")
    mode.add_argument("--registry", help="远程管理的 HTTPS registry.json 地址")
    mode.add_argument("--site", help="已配置的本机站点别名")
    parser.add_argument("--credentials-dir", type=Path, help="覆盖凭据目录，仅用于 --site")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init", help="初始化卷并创建首个管理员")
    p.add_argument("--label", help="管理员显示名")
    p.add_argument("--admin-id", help="指定管理员账号 ID（默认随机）")
    p.set_defaults(fn=cmd_init)

    p = sub.add_parser("inspect", help="只读预检，不启动恢复或数据库升级")
    p.add_argument("--owners", type=Path, help="预期所有者映射")
    p.add_argument("--zip", type=Path, help="预期核心包")
    p.set_defaults(fn=cmd_inspect)

    sub.add_parser("status", help="卷状态").set_defaults(fn=cmd_status)
    sub.add_parser("recover", help="恢复未完成操作").set_defaults(fn=cmd_recover)

    p = sub.add_parser("invite", help="创建作者账号（管理员）")
    p.add_argument("--token", help="管理员令牌")
    p.add_argument("--label", required=True)
    p.add_argument("--account-id")
    p.add_argument("--admin", action="store_true", help="创建管理员账号")
    p.set_defaults(fn=cmd_invite)

    p = sub.add_parser("freeze", help="冻结/解冻账号（管理员）")
    p.add_argument("--token")
    p.add_argument("--account", required=True)
    p.add_argument("--unfreeze", action="store_true")
    p.set_defaults(fn=cmd_freeze)

    p = sub.add_parser("accounts", help="列出账号（管理员）")
    p.add_argument("--token")
    p.set_defaults(fn=cmd_accounts)

    p = sub.add_parser("tokens", help="列出令牌（管理员或本人）")
    p.add_argument("--token", help="管理员或账号令牌")
    p.add_argument("--account")
    p.set_defaults(fn=cmd_tokens)

    p = sub.add_parser("issue", help="签发令牌")
    p.add_argument("--admin-token", help="管理员令牌（签发账号级令牌）")
    p.add_argument("--token", help="所有者令牌（签发协作者命名空间令牌）")
    p.add_argument("--account", required=True)
    p.add_argument("--namespace", help="限定到单个 Profile ID")
    p.add_argument("--label", default="")
    p.set_defaults(fn=cmd_issue)

    p = sub.add_parser("revoke", help="撤销令牌")
    p.add_argument("--admin-token", help="管理员令牌")
    p.add_argument("--token", help="所有者或本人令牌")
    p.add_argument("--token-id", required=True)
    p.add_argument("--reason", default="")
    p.set_defaults(fn=cmd_revoke)

    p = sub.add_parser("core-upgrade", help="通过发布引擎导入核心发行包（管理员）")
    p.add_argument("--token")
    p.add_argument("--zip", required=True, type=Path)
    p.add_argument("--idem-key")
    p.add_argument("--request-hash")
    p.set_defaults(fn=cmd_core_upgrade)

    p = sub.add_parser("withdraw-version", help="管理员永久撤回一个公开或历史版本")
    p.add_argument("--token")
    p.add_argument("--profile", required=True)
    p.add_argument("--version", required=True)
    p.add_argument("--confirm", help="远程撤回时确认 ID@版本")
    p.set_defaults(fn=cmd_withdraw)

    p = sub.add_parser("takedown", help="紧急下架（管理员）：默认停更，--hard 删除")
    p.add_argument("--token")
    p.add_argument("--profile", required=True)
    p.add_argument("--hard", action="store_true")
    p.add_argument("--idem-key")
    p.add_argument("--request-hash")
    p.add_argument("--confirm", help="远程永久下架时确认 ID")
    p.set_defaults(fn=cmd_takedown)

    for command, help_text in (("pause-writes", "持久停写"), ("resume-writes", "确认切换后恢复写入")):
        p = sub.add_parser(command, help=help_text)
        p.add_argument("--token", required=True)
        p.set_defaults(fn=cmd_maintenance)

    p = sub.add_parser("export", help="导出备份到空目录（需要无待完成操作）")
    p.add_argument("--dest", required=True)
    p.add_argument("--manifest", help="另写整卷摘要清单路径")
    p.set_defaults(fn=cmd_export)

    p = sub.add_parser("verify-export", help="校验备份镜像")
    p.add_argument("--dir", required=True)
    p.add_argument("--sha256", help="通过独立渠道核对的 backup.json 摘要")
    p.set_defaults(fn=cmd_verify_export)

    p = sub.add_parser("restore", help="从备份镜像恢复到新空目录（离线）")
    p.add_argument("--dir", required=True)
    p.add_argument("--dest", required=True)
    p.add_argument("--sha256", help="通过独立渠道核对的 backup.json 摘要")
    p.add_argument("--fork-site", action="store_true", help="另建独立站点并撤销原令牌")
    p.add_argument("--admin-id", help="独立站点的新令牌接收账号")
    p.set_defaults(fn=cmd_restore)

    p = sub.add_parser("import-site", help="从可信记录与站点 ZIP 初始化空卷")
    for field in ("token", "record", "archive", "owners"):
        p.add_argument("--" + field, required=True)
    p.set_defaults(fn=cmd_import_site)

    p = sub.add_parser("role", help="远程变更另一账号的管理员角色")
    p.add_argument("--token")
    p.add_argument("--account", required=True)
    p.add_argument("--role", choices=("admin", "author"), required=True)
    p.add_argument("--confirm", required=True)

    for name in remote.WRITES:
        sub.choices[name].add_argument("--request-id", help="远程写操作标识，省略时自动生成")
    p = sub.add_parser("request-status", help="查询远程管理操作结果")
    p.add_argument("--token")
    p.add_argument("--request-id", required=True)

    args = parser.parse_args(argv)
    if args.credentials_dir is not None and not args.site:
        parser.error("--credentials-dir 须配合 --site")
    if args.registry or args.site:
        if args.command not in remote.COMMANDS:
            parser.error("此操作仅支持本地数据卷")
        if getattr(args, "idem_key", None) or getattr(args, "request_hash", None):
            parser.error("远程模式请使用 --request-id")
        admin_token = getattr(args, "admin_token", None)
        token = getattr(args, "token", None)
        if args.site:
            if admin_token is not None or token is not None:
                parser.error("--site 不接受额外令牌参数")
        elif (admin_token or token) != "-" or (admin_token and token):
            parser.error("远程管理须在私有终端输入管理员令牌")
        if args.command in ("invite", "issue", "role") and not (sys.stdin.isatty() and sys.stderr.isatty()):
            parser.error("签发和角色变更须在私有交互终端执行")
    elif args.command in ("request-status", "role") or getattr(args, "request_id", None) or getattr(args, "confirm", None):
        parser.error("此参数仅用于远程管理")
    elif args.command in remote.COMMANDS and not (getattr(args, "token", None) or getattr(args, "admin_token", None)):
        parser.error("本地管理须提供令牌")
    try:
        for field in ("token", "admin_token"):
            if getattr(args, field, None) == "-":
                if not sys.stdin.isatty() or not sys.stderr.isatty():
                    raise EngineError("请在私有交互终端输入令牌")
                with warnings.catch_warnings():
                    warnings.simplefilter("error", getpass.GetPassWarning)
                    try:
                        setattr(args, field, getpass.getpass("令牌: "))
                    except (getpass.GetPassWarning, EOFError, OSError):
                        raise EngineError("无法安全读取令牌") from None
        if args.site:
            args.registry, args.token, identity = ack_credentials.load_site(args.site, args.credentials_dir)
            if identity.get("admin") is not True or "admin-api" not in identity.get("capabilities", []):
                raise EngineError("站点未启用管理接口或当前账号没有管理权限")
        if args.registry:
            result = remote.request(args)
            if "token" in result:
                print("新令牌仅显示一次，请私下交付：" + result.pop("token"), file=sys.stderr)
            print_json(result)
        else:
            args.fn(args)
    except ack_credentials.CredentialError as exc:
        parser.exit(1, f"凭据错误：{exc}\n")
    except EngineError as exc:
        parser.exit(1, "操作失败 [%s]: %s\n" % (exc.code, exc))


if __name__ == "__main__":
    main()
