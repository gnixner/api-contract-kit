"""Admin CLI for the registry volume. Runs offline against the mounted volume.

The CLI and the (phase-B) HTTP service are two front ends over the same Engine;
both take the cross-process write lock, so they can never publish concurrently.
Admin tokens are printed exactly once to stdout and never logged.
"""
import argparse
import getpass
import json
import sys
import warnings
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

from registryd import backup
from registryd.engine import Engine
from registryd.errors import EngineError, Forbidden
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
    engine = make_engine(args, require_core=False)
    try:
        engine.require_admin(_admin(engine, args))
        with engine.session() as (conn, _):
            rows = conn.execute(
                "SELECT id, label, is_admin, status, created_at FROM accounts ORDER BY created_at"
            ).fetchall()
        print_json([dict(r) for r in rows])
    finally:
        engine.close()


def cmd_tokens(args):
    engine = make_engine(args, require_core=False)
    try:
        actor = _admin(engine, args)
        account = args.account
        if not actor.is_admin:
            if account is not None and account != actor.account_id:
                raise Forbidden("只能查询自己的令牌")
            account = actor.account_id
        with engine.session() as (_, store):
            rows = store.list_tokens(account_id=account)
            if actor.namespace is not None:
                rows = [row for row in rows if row["id"] == actor.token_id]
        print_json([{"id": r["id"], "account": r["account_id"], "namespace": r["namespace"],
                     "label": r["label"], "createdAt": r["created_at"],
                     "lastUsedAt": r["last_used_at"],
                     "status": "revoked" if r["revoked_at"] else "active"}
                    for r in rows])
    finally:
        engine.close()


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


def cmd_export(args):
    volume = Volume(args.volume).require_initialized()
    manifest = backup.export_backup(volume, args.dest)
    if args.manifest:
        Path(args.manifest).write_bytes(backup.export_manifest_bytes(args.dest))
        print("MANIFEST=" + args.manifest)
    print_json(manifest)


def cmd_verify_export(args):
    print_json(backup.verify_export(args.dir))


def cmd_restore(args):
    print_json(backup.restore_backup(args.dir, args.dest))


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
    parser.add_argument("--volume", required=True, help="数据卷目录")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init", help="初始化卷并创建首个管理员")
    p.add_argument("--label", help="管理员显示名")
    p.add_argument("--admin-id", help="指定管理员账号 ID（默认随机）")
    p.set_defaults(fn=cmd_init)

    sub.add_parser("status", help="卷状态").set_defaults(fn=cmd_status)
    sub.add_parser("recover", help="恢复未完成操作").set_defaults(fn=cmd_recover)

    p = sub.add_parser("invite", help="创建作者账号（管理员）")
    p.add_argument("--token", required=True, help="管理员令牌")
    p.add_argument("--label", required=True)
    p.add_argument("--account-id")
    p.add_argument("--admin", action="store_true", help="创建管理员账号")
    p.set_defaults(fn=cmd_invite)

    p = sub.add_parser("freeze", help="冻结/解冻账号（管理员）")
    p.add_argument("--token", required=True)
    p.add_argument("--account", required=True)
    p.add_argument("--unfreeze", action="store_true")
    p.set_defaults(fn=cmd_freeze)

    p = sub.add_parser("accounts", help="列出账号（管理员）")
    p.add_argument("--token", required=True)
    p.set_defaults(fn=cmd_accounts)

    p = sub.add_parser("tokens", help="列出令牌（管理员或本人）")
    p.add_argument("--token", required=True, help="管理员或账号令牌")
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
    p.add_argument("--token", required=True)
    p.add_argument("--zip", required=True)
    p.add_argument("--idem-key")
    p.add_argument("--request-hash")
    p.set_defaults(fn=cmd_core_upgrade)

    p = sub.add_parser("withdraw-version", help="管理员永久撤回一个公开或历史版本")
    p.add_argument("--token", required=True)
    p.add_argument("--profile", required=True)
    p.add_argument("--version", required=True)
    p.set_defaults(fn=cmd_withdraw)

    p = sub.add_parser("takedown", help="紧急下架（管理员）：默认停更，--hard 删除")
    p.add_argument("--token", required=True)
    p.add_argument("--profile", required=True)
    p.add_argument("--hard", action="store_true")
    p.add_argument("--idem-key")
    p.add_argument("--request-hash")
    p.set_defaults(fn=cmd_takedown)

    p = sub.add_parser("export", help="导出备份到空目录（需要无待完成操作）")
    p.add_argument("--dest", required=True)
    p.add_argument("--manifest", help="另写整卷摘要清单路径")
    p.set_defaults(fn=cmd_export)

    p = sub.add_parser("verify-export", help="校验备份镜像")
    p.add_argument("--dir", required=True)
    p.set_defaults(fn=cmd_verify_export)

    p = sub.add_parser("restore", help="从备份镜像恢复到新空目录（离线）")
    p.add_argument("--dir", required=True)
    p.add_argument("--dest", required=True)
    p.set_defaults(fn=cmd_restore)

    p = sub.add_parser("import-site", help="从可信记录与站点 ZIP 初始化空卷")
    for field in ("token", "record", "archive", "owners"):
        p.add_argument("--" + field, required=True)
    p.set_defaults(fn=cmd_import_site)

    args = parser.parse_args(argv)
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
        args.fn(args)
    except EngineError as exc:
        parser.exit(1, "操作失败 [%s]: %s\n" % (exc.code, exc))


if __name__ == "__main__":
    main()
