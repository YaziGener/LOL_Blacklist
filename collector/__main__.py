"""运行 python -m collector。首次启动在网页「设置」中生成一次性配对码。"""

from __future__ import annotations

import argparse
import os
import sys
import threading
import time
from getpass import getpass
from pathlib import Path

from collector.monitor import Monitor
from collector.transport import Cloud, Device, PairingExpired, server_origin
from lol_blacklist.lcu import RealLCU
from lol_blacklist.mock_server import CHAMPIONS, FakeLCU


class DemoLCU(FakeLCU):
    def __init__(self):
        super().__init__()
        self.champ_select_game_id = time.time_ns() // 1_000_000

    def get(self, path, params=None, timeout=5.0):
        if path == "/lol-game-data/assets/v1/champion-summary.json":
            return [{"id": cid, "name": name} for cid, name in CHAMPIONS.items()]
        data = super().get(path, params, timeout)
        if path == "/lol-champ-select/v1/session":
            for player, position in zip(
                data["myTeam"], ("middle", "top", "jungle", "bottom", "utility")
            ):
                player["assignedPosition"] = position
        if path == "/lol-end-of-game/v1/eog-stats-block":
            data["gameId"] = 100000 + self.champ_select_game_id
        return data


def run_demo(monitor: Monitor, once: bool) -> None:
    engine = monitor.engine
    engine.session_recheck_delay = 0
    engine.eog_async = False
    stages = ("ChampSelect", "InProgress", "EndOfGame")
    if once:
        for phase in stages:
            engine.lcu.set_phase(phase)
            engine.poll_once()
            monitor.sync()
            print(f"模拟同步完成 {phase}")
        return

    def advance():
        while not monitor.stopping.is_set():
            for phase in stages:
                engine.lcu.set_phase(phase)
                if monitor.stopping.wait(12):
                    return

    threading.Thread(target=advance, daemon=True).start()
    monitor.run()


def prompt(label: str, tray: bool, secret: bool = False) -> str:
    if tray:
        from tkinter.simpledialog import askstring

        value = askstring("LOL 黑名单助手 · 设备配对", label, show="*" if secret else "")
        if value is None:
            raise SystemExit(0)
    else:
        if not sys.stdin or not sys.stdin.isatty():
            raise ValueError("缺少配对信息，请指定 --server 并提供 LOL_PAIR_CODE。")
        value = (getpass if secret else input)(label + " ")
    return value.strip()


def bind(path: Path, args, tray: bool) -> Cloud:
    device = Device.load(path)
    url = args.server or device.server or prompt("网站地址（例如 https://lol.example.com）", tray)
    origin = server_origin(url, args.demo)
    if device.server and device.server != origin:
        raise ValueError("此目录已绑定其他服务器。请用 --data-dir 指定新目录，避免上传旧数据。")
    device.server = origin
    cloud = Cloud(device)
    if args.code or not device.token or args.pair:
        code = args.code or prompt("请输入网页「设置」中的一次性配对码", tray, True)
        if not code.strip():
            raise ValueError("配对码不能为空。")
        cloud.pair(code, args.name or ("本机演示" if args.demo else "游戏电脑"))
        device.save(path)
    return cloud


def start(args, tray: bool) -> None:
    base = args.data_dir or Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "LOLBlacklistCollector"
    root = base.resolve() / ("demo" if args.demo else "live")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    credentials = root / "device.dat"
    cloud = bind(credentials, args, tray)
    monitor = Monitor(root, DemoLCU() if args.demo else RealLCU(), cloud)
    try:
        if args.demo:
            run_demo(monitor, args.once)
        elif tray:
            from collector.tray import run_tray

            run_tray(monitor, base.resolve())
        else:
            monitor.run()
    except PairingExpired:
        # 保留已绑定地址与队列，下次启动只需输入新配对码。
        cloud.device.token = ""
        cloud.device.save(credentials)
        raise
    finally:
        monitor.stop()
        cloud.http.close()


def main() -> int:
    parser = argparse.ArgumentParser(
        prog="python -m collector", description="LOL 黑名单助手 Windows 采集端"
    )
    parser.add_argument("--server", help="网页服务的 HTTPS 地址")
    parser.add_argument("--pair", action="store_true", help="在当前站点重新输入配对码")
    parser.add_argument(
        "--code",
        default=os.environ.pop("LOL_PAIR_CODE", None),
        help="一次性配对码，推荐通过交互输入或 LOL_PAIR_CODE 提供",
    )
    parser.add_argument("--name", help="在网站显示的设备名")
    parser.add_argument("--data-dir", type=Path, help="指定独立的采集端工作目录")
    parser.add_argument("--headless", action="store_true", help="关闭 Windows 托盘")
    parser.add_argument("--demo", action="store_true", help="连接本机测试服务，模拟对局")
    parser.add_argument("--once", action="store_true", help="模拟选人、对局、结算后退出")
    args = parser.parse_args()
    if args.once and not args.demo:
        parser.error("--once 仅用于 --demo")
    if os.name != "nt" and not args.demo:
        parser.error("真机采集需要 Windows。请用 --demo 测试。")
    tray = not args.demo and not args.headless
    try:
        if tray:
            from collector.tray import claim_instance

            instance = claim_instance()
            if instance is None:
                return 0
        start(args, tray)
    except KeyboardInterrupt:
        return 0
    # 无控制台 EXE 的最外层错误需要弹窗显示，包括 Windows 平台特有的异常。
    except Exception as exc:  # noqa: BLE001
        if tray:
            from tkinter.messagebox import showerror

            showerror("LOL 黑名单助手 · 采集端", str(exc))
        else:
            print(f"采集端启动或同步失败，{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
