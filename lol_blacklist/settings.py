"""应用设置(持久化到用户目录, 与数据目录解耦)。

为什么设置不放在数据目录里:
- 设置的作用之一就是"指定数据目录"; 若设置文件本身也存在该目录, 就形成循环依赖
  (换了目录 → 读不到设置 → 又回到默认目录);
- %APPDATA%\\LOLBlacklist 一定可写(即使项目所在盘离线也不影响), 保证设置始终读得到。

文件: %APPDATA%\\LOLBlacklist\\settings.json
结构: {"storage_dir": "D:\\\\我的数据" | null}
      null 表示"用默认目录"(项目内 data/, 不可写时回退 %APPDATA%\\LOLBlacklist)。

所有函数都不抛异常: 设置坏了只当没有设置, 绝不影响主流程。
"""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path

from . import paths

_LOCK = threading.RLock()
_FILE_NAME = "settings.json"
_PROBE = ".write-probe"


def config_dir() -> Path:
    """设置/回退数据的存放目录(用户级, 一定可写)。

    打包成 exe 后也是这里 —— 与"项目在哪"无关, 所以换目录/挪 exe 都不会读不到设置。
    """
    return paths.app_data_dir()


def settings_path() -> Path:
    return config_dir() / _FILE_NAME


def is_writable(d: Path) -> bool:
    """目录能否创建并写入(用探针文件实测, 不只看存在)。"""
    return paths.is_writable(d)


def default_storage_dir() -> Path:
    """默认存储目录。

    - 能认出项目目录 → 项目内 data/(保持和源码运行完全一致, 用户数据不会"搬家");
    - 认不出(例如 exe 被单独拷到桌面) → %APPDATA%\\LOLBlacklist, 避免往桌面乱写。
    """
    if paths.has_project():
        cand = paths.project_root() / "data"
        if paths.is_writable(cand):
            return cand
    return paths.app_data_dir()


def _defaults() -> dict:
    return {"storage_dir": None}


def load() -> dict:
    with _LOCK:
        try:
            raw = settings_path().read_text(encoding="utf-8")
            data = json.loads(raw)
            if isinstance(data, dict):
                out = _defaults()
                out["storage_dir"] = data.get("storage_dir") or None
                return out
        except Exception:
            pass
        return _defaults()


def save(data: dict) -> bool:
    """原子写; 失败返回 False(调用方据此提示用户)。"""
    with _LOCK:
        try:
            p = settings_path()
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_name(p.name + ".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                           encoding="utf-8")
            os.replace(tmp, p)
            return True
        except Exception:
            return False


def storage_dir() -> Path:
    """当前生效的存储目录: 用户设置(须可写) 优先, 否则默认目录。"""
    configured = load().get("storage_dir")
    if configured:
        p = Path(configured)
        if is_writable(p):
            return p
    return default_storage_dir()


def storage_file() -> Path:
    return storage_dir() / "blacklist.json"


def set_storage_dir(directory) -> bool:
    """设置存储目录; directory 为 None/空 → 恢复默认。返回是否写盘成功。"""
    data = load()
    data["storage_dir"] = str(directory) if directory else None
    return save(data)


def is_custom() -> bool:
    return bool(load().get("storage_dir"))
