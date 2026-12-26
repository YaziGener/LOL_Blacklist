"""在 Windows 上构建新版采集端。输出目录与旧版桌面助手独立。"""

import subprocess
import sys
import time
from pathlib import Path


def main() -> int:
    if sys.platform != "win32":
        raise SystemExit("需要在 Windows 环境构建 EXE。")
    root = Path(__file__).resolve().parents[1]
    name = "LOL黑名单采集端"
    build = root / "build" / "collector"
    target = root / "dist" / name
    if target.exists():
        target.rename(target.with_name(f"{name}-old-{time.strftime('%Y%m%d-%H%M%S')}"))
    build.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            sys.executable,
            "-m",
            "PyInstaller",
            "--onedir",
            "--noconsole",
            "--name",
            name,
            "--distpath",
            str(target.parent),
            "--workpath",
            str(build),
            "--specpath",
            str(build),
            "--paths",
            str(root),
            "--hidden-import",
            "pystray._win32",
            "--hidden-import",
            "win32crypt",
            "--icon",
            str(root / "assets" / "icon.ico"),
            "--add-data",
            f"{root / 'assets' / 'icon.png'};assets",
            str(root / "collector" / "__main__.py"),
        ],
        check=True,
        cwd=root,
    )
    exe = target / f"{name}.exe"
    if not exe.is_file():
        raise SystemExit("未找到构建产物。")
    print(f"已构建 {exe}，请与 _internal 目录一起复制。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
