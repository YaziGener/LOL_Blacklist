"""隔离测试库 + 真实 HTTP 连接 + 命令行模拟采集器，不使用常驻开发服务。"""

import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

import requests
import uvicorn

from cloud.api import create_app
from cloud.storage import Store

ROOT = Path(__file__).resolve().parents[1]


class EndToEnd(unittest.TestCase):
    def test_capture_and_browser(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            socket.socket() as sock,
            requests.Session() as browser,
        ):
            browser.trust_env = False
            sock.bind(("127.0.0.1", 0))
            origin = f"http://127.0.0.1:{sock.getsockname()[1]}"
            browser.headers["Origin"] = origin
            login = {"username": "demo", "password": "demo-12345678"}
            store = Store(Path(tmp) / "server.sqlite3", **login)
            app = create_app(store, origin, demo=True)
            server = uvicorn.Server(uvicorn.Config(app, log_level="error", timeout_graceful_shutdown=3))
            t = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
            t.start()
            try:
                for _ in range(100):
                    if server.started:
                        break
                    time.sleep(0.05)
                self.assertTrue(server.started)

                def request(path, body=None):
                    res = browser.request(
                        "GET" if body is None else "POST", origin + "/api/" + path, json=body, timeout=5
                    )
                    res.raise_for_status()
                    return res.json()

                request("login", login)
                request("demo/phase", {"phase": "Lobby"})
                request("blacklist", {"name": "认真对线中", "notes": "联调测试"})
                code = request("devices/pair", {})["code"]
                with browser.get(origin + "/events", stream=True, timeout=10) as stream:
                    stream.raise_for_status()
                    lines = stream.iter_lines()
                    self.assertEqual(next(lines), b": connected")
                    result = subprocess.run(
                        [
                            sys.executable,
                            "-m",
                            "collector",
                            "--demo",
                            "--once",
                            "--server",
                            origin,
                            "--data-dir",
                            tmp,
                        ],
                        env={**os.environ, "LOL_PAIR_CODE": code},
                        cwd=ROOT,
                        capture_output=True,
                        text=True,
                        timeout=35,
                        check=False,
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn("EndOfGame", result.stdout)
                    signal = next(json.loads(line[6:]) for line in lines if line.startswith(b"data: "))
                    self.assertIn(signal["type"], ("blacklist", "state", "settings", "history"))
                state = request("state")
                self.assertEqual(state["phase"], "EndOfGame")
                self.assertEqual(len(state["last_game"]["players"]), 10)
                self.assertEqual(request("history")["count"], 4)
                self.assertEqual(request("blacklist?q=联调测试")[0]["hit_count"], 1)
                self.assertEqual(len(request("settings")["devices"]), 1)
                self.assertTrue((Path(tmp) / "demo" / "cache.json").is_file())
                board = browser.get(origin + "/")
                if (ROOT / "frontend/dist/index.html").is_file():
                    self.assertIn('id="app"', board.text)
                    self.assertEqual(browser.get(origin + "/manifest.webmanifest").status_code, 200)
            finally:
                server.should_exit = True
                t.join(7)
                store.close()
