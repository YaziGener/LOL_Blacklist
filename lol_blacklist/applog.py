"""极简运行日志(落地文件, 便于"卡住"后排查现场)。

- 优先写 项目 logs/app.log; 若该目录不可写(E 盘掉线等) → 回退 %APPDATA%\\LOLBlacklist\\logs\\
- 超过 MAX_LINES 行自动截断保留最近一半;
- 任何写失败都静默忽略, 绝不影响主流程。
"""
from __future__ import annotations

import threading
import time
from pathlib import Path

from . import paths

MAX_LINES = 3000

_LOCK = threading.Lock()
_active: "Path | None" = None


def _candidates() -> list[Path]:
    """日志落点优先级: 项目 logs/ → 用户目录 logs/。

    打包成 exe 且认不出项目目录时, 只剩用户目录这一条(不会再往 exe 旁边乱写)。
    """
    cands: list[Path] = []
    if paths.has_project():
        cands.append(paths.project_root() / "logs" / "app.log")
    cands.append(paths.app_data_dir() / "logs" / "app.log")
    return cands


def log_path() -> Path:
    return _active or _candidates()[0]


def _trim(path: Path) -> None:
    try:
        lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
        if len(lines) > MAX_LINES:
            path.write_text("\n".join(lines[-(MAX_LINES // 2):]) + "\n", encoding="utf-8")
    except Exception:
        pass


def write(tag: str, msg: str) -> None:
    global _active
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} [{tag}] {msg}\n"
    with _LOCK:
        paths = ([_active] if _active else []) + [p for p in _candidates() if p != _active]
        for p in paths:
            try:
                p.parent.mkdir(parents=True, exist_ok=True)
                with p.open("a", encoding="utf-8") as f:
                    f.write(line)
                _active = p
                _trim(p)
                return
            except Exception:
                continue


def tail(n: int = 120) -> str:
    """读取日志末尾 n 行(供 --diag / 页面展示)。"""
    for p in ([_active] if _active else []) + _candidates():
        try:
            if p and p.exists():
                lines = p.read_text(encoding="utf-8", errors="ignore").splitlines()
                return "\n".join(lines[-n:])
        except Exception:
            continue
    return "(暂无日志)"
