"""LCU (League Client Update) 本地客户端连接层。

安全红线: 只通过拳头/腾讯客户端自带的本机 HTTPS API 读取数据。
绝不读游戏进程内存、绝不注入、绝不模拟键鼠、绝不代操作。

发现方式(国服与外服通用):
1. 从 LeagueClientUx.exe 进程命令行解析 --app-port / --remoting-auth-token
2. 兜底: 读取安装目录下的 lockfile (LeagueClient:pid:port:token:protocol)

BaseLCU 是可替换的传输接口 —— 真机用 RealLCU, 演示/自测用 FakeLCU(见 mock_server.py)。
"""
from __future__ import annotations

import base64
import re
from pathlib import Path

import psutil
import requests
import urllib3

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

CLIENT_PROC = "LeagueClientUx.exe"

# 16.19 起国服客户端把 remoting token 挪了位置, 见 _parse_cmdline 里的说明
_TOKEN_FLAGS = ("remoting-auth-token", "riotclient-auth-token")


def _flag_value_in(tokens: list[str], flag: str) -> str | None:
    """在命令行里搜 `--flag=value`(**含被嵌在别的参数值里的情况**)。

    为什么不能只看解析后的键: 16.19 国服实测 --
    `--remoting-auth-token` 不是独立参数, 而是塞在 `--tDALauncher=` 的值里:
        --tDALauncher=--remoting-auth-token=YAIV...
    只按 `--` 前缀解析键的话永远取不到它, 于是"未检测到客户端"。
    """
    needle = f"--{flag}="
    for t in tokens:
        idx = t.find(needle)
        if idx < 0:
            continue
        val = t[idx + len(needle):]
        for sep in (" ", '"', "'"):
            if sep in val:
                val = val.split(sep, 1)[0]
        if val:
            return val
    return None


def _re_first(text: str, pattern: str) -> str | None:
    m = re.search(pattern, text)
    return m.group(1) if m else None


class LCUError(Exception):
    """LCU 不可用(客户端未启动 / 正在重启 / 请求失败)。"""


class BaseLCU:
    """LCU 传输抽象, 真机与 Mock 共用。"""

    def get(self, path: str, params: dict | None = None, timeout: float = 5.0):
        raise NotImplementedError

    def describe(self) -> str:
        return "?"


class RealLCU(BaseLCU):
    """连接真实客户端的实现。"""

    def __init__(self):
        self._base: str | None = None
        self._session: requests.Session | None = None
        self._auth_header: dict | None = None
        self._install_dir: str | None = None
        self._source: str = ""          # 凭据来源(命令行/lockfile/客户端日志), 排查用

    # ------------------------------------------------------------------ discovery
    @staticmethod
    def _parse_cmdline(tokens: list[str]) -> dict:
        args: dict[str, str] = {}
        i = 0
        while i < len(tokens):
            t = tokens[i]
            if t.startswith("--"):
                key = t[2:].split("=", 1)[0]
                if "=" in t:
                    args[key] = t[2:].split("=", 1)[1]
                elif i + 1 < len(tokens):
                    args[key] = tokens[i + 1]
                    i += 1
            i += 1
        # 补充一轮"子串搜索": 新版客户端会把 token 藏在别的参数值里
        # (详见 _flag_value_in 的说明), 光看解析出的键取不到。
        for flag in _TOKEN_FLAGS + ("app-port",):
            if not args.get(flag):
                found = _flag_value_in(tokens, flag)
                if found:
                    args[flag] = found
        return args

    def _find_client(self):
        """返回 (cmdline 参数, install-directory), 找不到返回 (None, None)。"""
        for proc in psutil.process_iter(["name", "cmdline"]):
            try:
                name = (proc.info.get("name") or "").lower()
                if name == CLIENT_PROC.lower():
                    args = self._parse_cmdline(proc.info.get("cmdline") or [])
                    return args, args.get("install-directory")
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                continue
        return None, None

    @staticmethod
    def _read_lockfile(install_dir: str | None):
        if not install_dir:
            return None
        for cand in (Path(install_dir) / "lockfile",
                     Path(install_dir) / "LeagueClient" / "lockfile"):
            try:
                parts = cand.read_text(encoding="utf-8", errors="ignore").strip().split(":")
                # LeagueClient:pid:port:token:protocol
                if len(parts) >= 4:
                    return parts
            except OSError:
                continue
        return None

    @staticmethod
    def _read_client_log(install_dir: str | None):
        """兜底: 从最近的 LeagueClient 日志里挖端口/token。

        国服/WeGame 的 lockfile 本来就是空的(社区实测), 所以命令行取不到时,
        日志是最实用的一层 —— 客户端会把本轮凭据写进 LeagueClient.log。
        只读最近 2 个日志的尾部, 免得每次发现都去扫大文件。
        注意: 日志里的 token 是本轮的; 上一轮的已失效(会返回 401)。
        """
        if not install_dir:
            return None
        root = Path(install_dir)
        cands: list[Path] = []
        for pat in ("Logs/*.log", "../Game/Logs/LeagueClient Logs/*.log"):
            try:
                cands += [f for f in root.glob(pat) if f.is_file()]
            except OSError:
                continue
        try:
            cands.sort(key=lambda f: f.stat().st_mtime, reverse=True)
        except OSError:
            return None
        for f in cands[:2]:
            try:
                text = f.read_text(encoding="utf-8", errors="ignore")[-2_000_000:]
            except OSError:
                continue
            token = _re_first(
                text, r"(?:remoting-auth-token|RiotClientAuthToken)[=:\s\"']+([A-Za-z0-9_\-]{10,})")
            port = _re_first(text, r"--app-port[=:\s\"']+(\d{2,5})")
            if token and port:
                return ["LeagueClient", "0", port, token, "https"]
        return None

    def _discover(self):
        args, install_dir = self._find_client()
        port = token = None
        source = ""
        if args:
            port = args.get("app-port")
            token = args.get("remoting-auth-token")
            if port and token:
                source = "命令行"
        if (not port or not token) and install_dir:
            lock = self._read_lockfile(install_dir)   # 外服走这条; 国服/WeGame 通常是空文件
            if lock:
                port = port or lock[2]
                token = token or lock[3]
                source = source or "lockfile"
        if (not port or not token) and install_dir:
            lg = self._read_client_log(install_dir)
            if lg:
                port = port or lg[2]
                token = token or lg[3]
                source = source or "客户端日志"
        if not port or not token:
            raise LCUError("未检测到游戏客户端 (LeagueClientUx.exe), 请先启动游戏")
        self._source = source
        self._base = f"https://127.0.0.1:{port}"
        basic = base64.b64encode(f"riot:{token}".encode("ascii")).decode("ascii")
        self._auth_header = {"Authorization": f"Basic {basic}"}
        self._install_dir = install_dir
        if self._session is None:
            self._session = requests.Session()
            self._session.verify = False  # 客户端自签证书

    # ------------------------------------------------------------------ request
    def get(self, path: str, params: dict | None = None, timeout: float = 5.0):
        if self._base is None:
            self._discover()
        try:
            resp = self._session.get(self._base + path, params=params,
                                     headers=self._auth_header, timeout=timeout)
            if resp.status_code == 404:
                # LCU 对"当前阶段不存在"的端点返回 404(如大乱斗中拉排位)
                raise LCUError(f"LCU 404: {path}")
            resp.raise_for_status()
            if resp.status_code == 204 or not resp.content:
                return {}
            try:
                return resp.json()
            except ValueError:
                return {"_text": resp.text}
        except LCUError:
            raise
        except requests.RequestException as exc:
            # 客户端可能正在重启/退出, 下次调用重新发现
            self._base = None
            raise LCUError(f"连接客户端失败: {exc}") from exc

    def describe(self) -> str:
        if not self._base:
            return "not-connected"
        return f"{self._base} [{self._source}]" if self._source else self._base
