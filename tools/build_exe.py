"""打包成 Windows exe(PyInstaller, onedir 模式)。

用法:
    .venv\\Scripts\\python tools\\build_exe.py

产物:
    dist\\LOL黑名单助手\\LOL黑名单助手.exe     ← 双击这个, 或右键"发送到→桌面快捷方式"
    dist\\LOL黑名单助手\\_internal\\            ← 依赖目录, 必须和 exe 放一起

为什么 onedir 而不是 onefile:
- 启动快(onefile 每次运行都要把几十 MB 解包到临时目录);
- 杀软误报少(onefile 的自解压行为经常被拦)。

为什么用"改名挪走"而不是删除旧产物:
    受限环境(本机沙箱)会把 shutil.rmtree 换成回收站实现, 并拦截"一次删除大量文件",
    直接让打包中断。改名不触发删除守卫, 而且产物本来就是可重建的。
    残留的 `..._old-<时间戳>` 目录确认新版本没问题后手动删掉即可。

路径怎么找项目:
    exe 启动后会从自己所在目录逐级向上找 assets/webui.html ——
    所以放在 项目\\dist\\LOL黑名单助手\\ 下能认出项目, data/、logs/ 用的还是项目里那份,
    不会另起一份让用户"以为数据丢了"。认不出时(例如把 exe 单独拷到桌面)数据改落
    %APPDATA%\\LOLBlacklist。
"""
from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = "LOL黑名单助手"
SEP = ";"          # Windows 的 --add-data 分隔符
ICON = ROOT / "assets" / "icon.ico"


def move_aside(path: Path) -> None:
    """把旧产物改名挪走(不删除), 免得打包时踩到"批量删除"限制。"""
    if not path.exists():
        return
    stamp = time.strftime("%Y%m%d-%H%M%S")
    moved = path.with_name(f"{path.name}_old-{stamp}")
    try:
        path.rename(moved)
        print(f"[提示] 旧产物已挪到 {moved.name} —— 确认新版本没问题后可以删掉它")
    except Exception as exc:
        print(f"[警告] 挪走旧产物失败({exc}); 若打包随后失败, 请手动清掉 {path}")


if not ICON.exists():
    print(f"[警告] 找不到图标 {ICON}(exe 会用默认图标)")

args = [
    sys.executable, "-m", "PyInstaller",
    "--noconfirm",
    # 注意: 不加 --clean —— 它会去清 workpath, 同样触发批量删除限制
    "--name", APP,
    "--noconsole",                      # 无控制台: 出问题靠弹窗+日志(见 main.fatal_report)
    "--distpath", str(ROOT / "dist"),
    "--workpath", str(ROOT / "build"),
    "--specpath", str(ROOT / "build"),
    # 资源打进 exe 作为兜底; 运行时优先用项目里的那份(改页面不用重新打包)
    "--hidden-import", "pystray._win32",
    "--hidden-import", "uvicorn.logging",
    "--hidden-import", "uvicorn.loops.auto",
    "--hidden-import", "uvicorn.protocols.http.auto",
    "--hidden-import", "uvicorn.protocols.websockets.auto",
    "--hidden-import", "uvicorn.lifespan.on",
    # 这些跟本程序无关, 明确排掉以免把体积撑大
    "--exclude-module", "mcp",
    "--exclude-module", "pytest",
    "--exclude-module", "numpy",
    "--exclude-module", "matplotlib",
    "--exclude-module", "tkinter.test",
]
if ICON.exists():
    args += ["--icon", str(ICON)]
for name in ("webui.html", "icon.png", "icon.ico"):
    src = ROOT / "assets" / name
    if src.exists():
        args += ["--add-data", f"{src}{SEP}assets"]
    else:
        print(f"[警告] 缺少资源 {src}")
args.append(str(ROOT / "main.py"))

print("PyInstaller 参数:")
print("  " + " ".join(args))
print()

out_dir = ROOT / "dist" / APP
# 必须让 dist/<name> 与 build/ 都不存在: 否则 PyInstaller 会去删旧产物/旧缓存,
# 在受限环境里会触发"批量删除"限制而中断打包。
move_aside(out_dir)
move_aside(ROOT / "build")

rc = subprocess.call(args, cwd=str(ROOT))
exe = out_dir / f"{APP}.exe"
print()
print(f"PyInstaller 退出码 = {rc}")
print(f"exe 路径 = {exe}")
print(f"exe 存在 = {exe.exists()}")
if exe.exists():
    size_mb = sum(f.stat().st_size for f in out_dir.rglob("*") if f.is_file()) / 1024 / 1024
    print(f"产物体积 ≈ {size_mb:.1f} MB")
    print("下一步: 右键这个 exe → 发送到 → 桌面快捷方式")
sys.exit(rc)
