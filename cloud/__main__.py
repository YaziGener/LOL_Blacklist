"""python -m cloud --demo 或 python -m cloud --init 后运行 python -m cloud。"""

import argparse
import getpass
import os
import tempfile
from contextlib import ExitStack
from pathlib import Path

import uvicorn

from .api import WEB_ROOT, create_app
from .auth import check_origin
from .storage import Store


def main():
    parser = argparse.ArgumentParser(description="LOL 黑名单助手 · 个人 Web 服务")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--demo", action="store_true", help="只在本机用临时数据库演示")
    action.add_argument("--init", action="store_true", help="交互创建个人账号后退出")
    action.add_argument("--import-data", type=Path, help="从旧数据目录或 Web 导出文件导入空库")
    action.add_argument("--backup", action="store_true", help="创建并校验今日备份")
    parser.add_argument("--data-dir", type=Path, default=Path(os.getenv("LOL_DATA", ".cloud")))
    parser.add_argument("--port", type=int, default=8876)
    parser.add_argument("--container", action="store_true", help="容器内监听，需设置 LOL_ORIGIN")
    args = parser.parse_args()
    os.umask(0o077)
    local_origin = f"http://127.0.0.1:{args.port}"
    origin = local_origin if args.demo else os.getenv("LOL_ORIGIN", local_origin).rstrip("/")
    if args.container and (args.demo or check_origin(origin)):
        parser.error("容器运行需配置独立的 HTTPS 站点地址 LOL_ORIGIN，不能启用演示")
    with ExitStack() as stack:
        folder = (
            Path(stack.enter_context(tempfile.TemporaryDirectory())) if args.demo else args.data_dir
        )
        db = folder / "assistant.sqlite3"
        username = password = ""
        if args.demo:
            username, password = "demo", "demo-12345678"
        elif args.init:
            if db.exists():
                parser.error("数据库已存在，为防止覆盖请改用空数据目录")
            username = input("个人账号名 [admin] ").strip() or "admin"
            password = getpass.getpass("设置密码（至少 12 个字符） ")
            if not 12 <= len(password) <= 256 or password != getpass.getpass("再次输入密码 "):
                parser.error("密码长度不符合要求或两次输入不一致")
        elif not db.exists():
            parser.error("请先执行 python -m cloud --init 创建个人账号")
        store = Store(db, username, password)
        stack.callback(store.close)
        if args.init:
            print("个人账号已初始化。")
        elif args.backup:
            print(store.backup())
        elif args.import_data:
            from .migration import migrate

            count, games = migrate(store, args.import_data)
            print(f"已导入黑名单 {count} 条、对局 {games} 局。原始数据保持不变。")
        else:
            if not (WEB_ROOT / "index.html").exists():
                print("尚未构建前端，仅提供 API。可在 frontend 运行 npm run build 后重启。")
            app = create_app(store, origin, demo=args.demo)
            uvicorn.run(
                app,
                host="0.0.0.0" if args.container else "127.0.0.1",
                port=args.port,
                access_log=False,
                proxy_headers=False,
                timeout_graceful_shutdown=3,
            )


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError) as exc:
        raise SystemExit(str(exc)) from exc
