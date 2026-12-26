"""配对和单向发起的同步请求。游戏客户端的 Session 和凭据不进入这里。"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit

import requests


class PairingExpired(Exception):
    pass


def server_origin(url: str, demo: bool = False) -> str:
    parts = urlsplit(url.strip())
    local = parts.hostname in {"localhost", "127.0.0.1", "::1"}
    if (
        not parts.hostname
        or parts.username is not None
        or parts.path not in {"", "/"}
        or parts.query
        or parts.fragment
        or "\\" in parts.netloc
        or parts.port == 0
        or parts.scheme not in ({"http", "https"} if local else {"https"})
    ):
        raise ValueError("请输入完整的 HTTPS 站点地址，只有本机测试允许 HTTP。")
    if demo and not local:
        raise ValueError("模拟模式只允许连接本机测试服务。")
    host = "[::1]" if parts.hostname == "::1" else parts.hostname
    return f"{parts.scheme}://{host}" + (f":{parts.port}" if parts.port else "")


def atomic_write(path: Path, data: bytes) -> None:
    name = None
    try:
        with NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
            name = Path(tmp.name)
            tmp.write(data)
        os.replace(name, path)
    finally:
        if name is not None:
            name.unlink(missing_ok=True)


@dataclass
class Device:
    server: str
    token: str = field(default="", repr=False)

    def save(self, path: Path) -> None:
        data = json.dumps({"server": self.server, "token": self.token}).encode()
        if os.name == "nt":
            import win32crypt

            data = win32crypt.CryptProtectData(data, "LOL 黑名单采集端")
        atomic_write(path, data)

    @classmethod
    def load(cls, path: Path) -> Device:
        if not path.exists():
            return cls("")
        data = path.read_bytes()
        if os.name == "nt":
            import win32crypt

            _, data = win32crypt.CryptUnprotectData(data)
        return cls(**json.loads(data))


class Cloud:
    def __init__(self, device: Device):
        self.device = device
        self.http = requests.Session()
        # 不继承本机代理、netrc 或旧版 LCU 的自签证书例外。
        self.http.trust_env = False

    def _request(self, action: str, payload: dict) -> dict:
        headers = {}
        if action == "sync":
            headers["Authorization"] = f"Bearer {self.device.token}"
        reply = self.http.post(
            f"{self.device.server}/api/collector/{action}",
            json=payload,
            headers=headers,
            timeout=(3, 6),
            allow_redirects=False,
        )
        if action == "sync" and reply.status_code == 401:
            raise PairingExpired("设备已失效，请重新启动采集端并配对。")
        if not 200 <= reply.status_code < 300:
            hint = "，请检查配对码是否有效" if action == "pair" else ""
            raise requests.RequestException(f"服务端返回 HTTP {reply.status_code}{hint}")
        result = reply.json()
        if not isinstance(result, dict):
            raise requests.RequestException("服务端未返回有效的同步信息。")
        return result

    def pair(self, code: str, name: str) -> None:
        data = self._request("pair", {"code": code.strip(), "name": name})
        token = data.get("token")
        if not isinstance(token, str) or not token:
            raise ValueError("配对响应缺少设备凭据。")
        self.device.token = token

    def sync(self, payload: dict) -> dict:
        data = self._request("sync", payload)
        revision = data.get("revision")
        rows = data.get("blacklist")
        if (
            data.get("ok") is not True
            or type(revision) is not int
            or (rows is None and revision != payload["revision"])
            or (rows is not None and not isinstance(rows, list))
        ):
            raise ValueError("同步响应不完整，保留待传对局。")
        return data
