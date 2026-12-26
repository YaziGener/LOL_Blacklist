"""统一解析「项目目录 / 资源文件 / 用户目录」, 兼顾源码运行与 PyInstaller 打包。

为什么单独搞一个:
- 源码运行时, 项目根 = 本包的父目录;
- 打成 exe 后, `__file__` 落在 PyInstaller 的临时解包目录(_MEIPASS)里,
  再拿它去算 data/、assets/、logs/ 全是错的 —— 会表现为"打包后数据不见了 / 页面 404 / 日志写进临时目录"。
所以凡是"要落到磁盘上的东西", 一律走这里, 不要自己写 Path(__file__).parents[1]。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

# 项目根的识别特征: 有 assets/webui.html 就算认出了项目目录
_PROBE = ("assets", "webui.html")


def is_frozen() -> bool:
    """是否运行在 PyInstaller 打出的 exe 里。"""
    return bool(getattr(sys, "frozen", False))


def bundle_dir() -> Path | None:
    """PyInstaller 的解包目录(资源被打进 exe 时落在这里, 用完即销)。"""
    meipass = getattr(sys, "_MEIPASS", None)
    return Path(meipass) if meipass else None


def project_root() -> Path:
    """工作目录(数据、日志、页面都相对它)。

    - 源码运行: 包父目录;
    - 打包运行: 从 exe 所在目录逐级向上找带 assets/webui.html 的目录。
      这样把 exe 放在 项目\\dist\\xxx\\ 下也能认出项目 —— 数据和页面用的还是项目里的那份,
      不会另起一份, 用户不会"以为数据丢了";
    - 实在找不到(比如把 exe 单独拷到桌面): 返回 exe 所在目录, 数据会改走用户目录(见 app_data_dir)。
    """
    if not is_frozen():
        return Path(__file__).resolve().parents[1]
    exe_dir = Path(sys.executable).resolve().parent
    for base in (exe_dir, *exe_dir.parents):
        try:
            if (base / _PROBE[0] / _PROBE[1]).exists():
                return base
        except OSError:
            continue
    return exe_dir


def has_project() -> bool:
    """project_root() 是否真的指向一个项目目录(而不是 exe 单独躺着的目录)。"""
    try:
        return (project_root() / _PROBE[0] / _PROBE[1]).exists()
    except OSError:
        return False


def resource(rel: str) -> Path:
    """定位随程序分发的资源(如 assets/webui.html)。

    优先项目目录里的那份(改页面不用重新打包 exe), 退而求其次用打进 exe 的那份。
    """
    p = project_root() / rel
    if p.exists():
        return p
    b = bundle_dir()
    if b is not None:
        q = b / rel
        if q.exists():
            return q
    return p


def app_data_dir() -> Path:
    """用户级目录: 设置与"找不到项目时的数据"落这里(一定可写)。"""
    base = Path(os.environ.get("APPDATA") or Path.home())
    return base / "LOLBlacklist"


def is_writable(d: Path | str) -> bool:
    """目录能否创建并写入(探针实测, 不只看存在)。"""
    try:
        d = Path(d)
        d.mkdir(parents=True, exist_ok=True)
        probe = d / ".write-probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return True
    except Exception:
        return False
