"""Windows 托盘和可选的当前用户登录自启。"""

from __future__ import annotations

import subprocess
import sys
import threading
import webbrowser
import winreg
from pathlib import Path

import pystray
import win32api
import win32event
import winerror
from PIL import Image

from lol_blacklist.paths import resource

from .monitor import Monitor

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
APP = "LOLBlacklistCollector"


def claim_instance():
    mutex = win32event.CreateMutex(None, False, "Local\\" + APP)
    if win32api.GetLastError() == winerror.ERROR_ALREADY_EXISTS:
        return None
    return mutex


def autostart_enabled(item) -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            return bool(winreg.QueryValueEx(key, APP)[0])
    except FileNotFoundError:
        return False


def run_tray(monitor: Monitor, data_dir: Path) -> None:
    def toggle(icon, item):
        try:
            with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
                if autostart_enabled(item):
                    winreg.DeleteValue(key, APP)
                else:
                    # 固定使用已配对的本机目录，绝不把配对码带进启动参数。
                    command = subprocess.list2cmdline([sys.executable, "--data-dir", str(data_dir)])
                    winreg.SetValueEx(key, APP, 0, winreg.REG_SZ, command)
        except OSError:
            icon.notify("系统未允许修改登录启动项。", "未能保存设置")

    def open_site(icon, item):
        webbrowser.open(monitor.cloud.device.server)

    def quit_app(icon, item):
        monitor.stop()
        icon.stop()

    menu = pystray.Menu(
        pystray.MenuItem(lambda item: monitor.status, None, enabled=False),
        pystray.MenuItem("打开黑名单助手", open_site, default=True),
        pystray.MenuItem(
            "登录时启动", toggle, checked=autostart_enabled, visible=bool(getattr(sys, "frozen", False))
        ),
        pystray.MenuItem("退出", quit_app),
    )
    icon = pystray.Icon(APP, Image.open(resource("assets/icon.png")), "LOL 黑名单助手", menu)
    errors = []

    def notify(title, message):
        try:
            icon.notify(message, title)
        except (OSError, NotImplementedError):
            pass

    def worker():
        try:
            monitor.run()
        # 托盘退出后在主线程重新抛出，交给入口统一报告。
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)
        finally:
            icon.stop()

    thread = threading.Thread(target=worker, name="cloud-sync")

    def ready(icon):
        icon.visible = True
        monitor.notify = notify
        thread.start()

    try:
        icon.run(setup=ready)
    finally:
        monitor.stop()
        if thread.is_alive():
            thread.join()
    if errors:
        raise errors[0]
