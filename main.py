"""LOL 黑名单助手入口。

用法:
    python main.py                真机模式: 启动本地 Web 控制台(默认 http://127.0.0.1:8765) + 托盘
    python main.py --demo         演示模式(内置模拟 LCU, 页面内可一键推进对局阶段)
    python main.py --legacy-gui   旧版桌面小窗界面(tkinter, 已由 Web 控制台取代)
    python main.py --no-browser   不自动打开浏览器(托盘仍在)
    python main.py --headless     无托盘无浏览器(供脚本/调试), 可用 API 驱动
    python main.py --probe        真机字段校准: 打印客户端原始 JSON 字段, 一次即退出
    python main.py --debug        打印调试日志与原始 JSON 摘要(首次真机校准用)
    python main.py --selftest     无界面自测(不需游戏/界面)

Web 控制台页面即黑名单管理与一键拉黑的可视化入口; 引擎仍每秒只读轮询 LCU。
"""
from __future__ import annotations

import argparse
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

# 无控制台运行时(pythonw / 打包成的窗口程序), sys.stdout 与 sys.stderr 都是 None。
# 这时任何一句 print(..., flush=True)、sys.stdout.write() 都会抛 AttributeError,
# 而异常又没人看见 —— 表现就是「双击了但什么都没发生」。补上空设备堵掉这个坑。
for _stream in ("stdout", "stderr"):
    if getattr(sys, _stream, None) is None:
        try:
            setattr(sys, _stream, open(os.devnull, "w", encoding="utf-8"))
        except Exception:
            pass

from lol_blacklist import paths  # noqa: E402

# 打包成 exe 后 __file__ 落在临时解包目录, 必须换成真实工作目录,
# 否则 data/、assets/、logs/ 全部会算错(表现为"打包后数据不见了")。
ROOT = paths.project_root()


def fatal_report(msg: str) -> None:
    """启动失败时把话说清楚: 落日志 + 弹窗。

    为什么要有这个: 之前用 pythonw/打包成窗口程序启动时没有控制台, 一旦出错就
    「双击了但什么都没发生」—— 排查全靠猜。宁可弹个框, 也不要静默死掉。
    """
    log_path = None
    try:
        log_path = paths.app_data_dir() / "启动失败.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a", encoding="utf-8") as f:
            f.write(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} =====\n{msg}\n")
    except Exception:
        pass
    body = msg.strip()[-1500:]
    if log_path is not None:
        body += f"\n\n—— 完整信息已写入:\n{log_path}"
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, body, "LOL 黑名单助手 · 启动失败", 0x10)
    except Exception:
        try:
            print(msg, file=sys.stderr)
        except Exception:
            pass


def storage_file() -> Path:
    """黑名单 JSON 文件位置。

    优先级: 界面「设置」里指定的目录 > 项目 data/ > %APPDATA%\\LOLBlacklist。
    解析逻辑见 lol_blacklist/settings.py(storage_dir 会实测目录可写性)。
    """
    try:
        from lol_blacklist import settings as _st
        d = _st.storage_dir()
        if _st.is_custom():
            print(f"[提示] 使用自定义数据目录: {d}")
        return d / "blacklist.json"
    except Exception:
        # 设置模块出问题时回退到原逻辑, 保证程序仍能启动
        cand = ROOT / "data" / "blacklist.json"
        try:
            cand.parent.mkdir(parents=True, exist_ok=True)
            probe = cand.parent / ".write-probe"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
            return cand
        except OSError:
            base = Path(os.environ.get("APPDATA") or Path.home())
            print("[警告] 数据目录不可写, 黑名单将存到用户目录")
            return base / "LOLBlacklist" / "blacklist.json"


def _missing_deps() -> list[str]:
    missing = []
    for name in ("requests", "psutil", "pystray", "PIL", "fastapi", "uvicorn"):
        try:
            __import__(name)
        except ImportError:
            missing.append(name)
    return missing


def _already_serving(port: int) -> bool:
    """该端口上是否已有本程序在跑(用 /api/state 探测, 不会误判成别的服务)。

    作用是让"双击启动"变成幂等: 已开则只把控制台打开, 不再起第二个实例
    (两个实例会同时轮询 LCU、同时写数据文件)。
    """
    import json as _json
    import urllib.request
    try:
        with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/api/state", timeout=1.2) as resp:
            if resp.status != 200:
                return False
            data = _json.loads(resp.read().decode("utf-8", "ignore"))
            return isinstance(data, dict) and "phase" in data and "version" in data
    except Exception:
        return False


# ====================================================================== Web 控制台(默认)
def run_web(args: argparse.Namespace) -> None:
    import webbrowser

    import uvicorn

    from lol_blacklist.blacklist import Blacklist
    from lol_blacklist.broadcast import Broadcaster
    from lol_blacklist.events import BlacklistEngine
    from lol_blacklist.webapp import create_app
    from lol_blacklist.webui import WebUI

    port = args.port
    url = f"http://127.0.0.1:{port}/"

    # 幂等启动: 已经在跑就只打开控制台, 避免起第二个实例。
    # 以前这里只 print + 开浏览器 —— 而 pythonw / 打包成窗口程序后没有控制台,
    # 用户双击后看不到任何反馈, 就会以为"启动器坏了"。所以补一个提示框。
    if _already_serving(port):
        print(f"检测到已有实例在运行, 直接打开控制台: {url}")
        if not (args.headless or args.no_browser):
            try:
                webbrowser.open(url)
            except Exception:
                pass
            try:
                import ctypes
                ctypes.windll.user32.MessageBoxW(
                    None,
                    "程序已经在运行了，已为你打开控制台：\n"
                    f"{url}\n\n"
                    "（要退出：在任务栏右下角的托盘图标上右键 → 退出）",
                    "LOL 黑名单助手", 0x40)
            except Exception:
                pass
        return

    repo = Blacklist(storage_file())
    demo = args.demo

    if demo:
        from lol_blacklist.mock_server import DEMO_SEED, FakeLCU
        lcu = FakeLCU()
        if repo.count() == 0:
            for puuid, sid, name in DEMO_SEED:
                repo.add(puuid=puuid, summoner_id=sid, display_name=name,
                         notes="演示预置(可在面板删除)")
    else:
        from lol_blacklist.lcu import RealLCU
        lcu = RealLCU()

    broadcaster = Broadcaster()
    webui = WebUI(broadcaster, demo=demo)
    engine = BlacklistEngine(lcu, repo, webui, debug=args.debug)
    webui.engine = engine

    app = create_app(repo, broadcaster, engine, demo=demo)

    config = uvicorn.Config(app, host="127.0.0.1", port=port,
                            log_level="warning", access_log=False)
    server = uvicorn.Server(config)
    threading.Thread(target=server.run, daemon=True, name="uvicorn").start()
    for _ in range(100):  # 等服务就绪(含 lifespan 完成)
        if server.started:
            break
        time.sleep(0.05)

    engine.start()
    webui.start_sampler()
    print(f"LOL 黑名单助手: {'演示模式 ' if demo else ''}控制台 {url}")

    def _shutdown():
        engine.stop()
        webui.stop()
        server.should_exit = True

    def _open():
        webbrowser.open(url)

    if not args.headless and not args.no_browser:
        threading.Timer(0.6, _open).start()

    if args.headless or args.no_browser:
        print("(未自动打开浏览器; 按 Ctrl+C 退出)")
        try:
            while True:
                time.sleep(1)
                if not server.started:
                    break
        except KeyboardInterrupt:
            pass
        _shutdown()
        return

    # 带托盘: 托盘在主线线程运行
    try:
        import pystray
        from PIL import Image

        from lol_blacklist.ui import load_icon_image as _icon
    except Exception as exc:  # pragma: no cover
        # 以前这里是静默 _shutdown() —— 用户只看到"双击了但没反应"。现在报出来。
        _shutdown()
        fatal_report(f"托盘组件加载失败, 程序无法以「托盘模式」运行。\n"
                     f"可改用「调试.bat」查看详细输出。\n\n{type(exc).__name__}: {exc}")
        return
    img: Image.Image | None = _icon()
    if img is None:  # pragma: no cover
        img = Image.new("RGBA", (1, 1), (0, 0, 0, 0))

    def _tray_quit(_icon_, _item=None):
        _shutdown()
        try:
            _icon_.stop()
        except Exception:
            pass
        os._exit(0)

    menu = pystray.Menu(
        pystray.MenuItem("打开控制台", lambda *_: _open()),
        pystray.MenuItem("演示模式" if demo else "真机模式 · 仅提醒不代操作", None, enabled=False),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("退出", _tray_quit),
    )
    tray = pystray.Icon("lol_blacklist", img, f"LOL 黑名单助手 · 127.0.0.1:{port}", menu)
    tray.run()
    _shutdown()


# ====================================================================== 旧版桌面界面(可选)
def run_legacy_gui(args: argparse.Namespace) -> None:
    from lol_blacklist.blacklist import Blacklist
    from lol_blacklist.events import BlacklistEngine
    from lol_blacklist.ui import App

    repo = Blacklist(storage_file())
    if args.demo:
        from lol_blacklist.mock_server import DEMO_SEED, FakeLCU
        lcu = FakeLCU()
        if repo.count() == 0:
            for puuid, sid, name in DEMO_SEED:
                repo.add(puuid=puuid, summoner_id=sid, display_name=name,
                         notes="演示预置(可删除)")
    else:
        from lol_blacklist.lcu import RealLCU
        lcu = RealLCU()

    app = App(repo, debug=args.debug)
    engine = BlacklistEngine(lcu, repo, app, debug=args.debug)
    app.on_quit = engine.stop
    app.set_status("演示模式(旧界面)" if args.demo else "未检测到客户端, 等待启动...")
    engine.start()
    try:
        app.run()
    finally:
        engine.stop()


# ====================================================================== 真机字段校准
def run_probe() -> int:
    """连接真实客户端, 打印关键端点的原始 JSON 字段, 便于按实际客户端版本校准。

    建议: 在「选人阶段」或「结算阶段」运行, 输出最完整; 大厅运行也能验证连接。
    """
    import json

    print("=" * 60)
    print("真机字段校准 --probe：读取客户端本地 API 原始 JSON（纯只读）")
    print("提示：请在『选人阶段』或『结算阶段』运行可看到最完整字段。")
    print("把下方输出贴给助手，即可按国服实际字段定稿 resolver.py。")
    print("=" * 60)
    try:
        from lol_blacklist.lcu import LCUError, RealLCU
    except ImportError:
        print("缺少依赖, 请先: python -m pip install -r requirements.txt")
        return 1

    lcu = RealLCU()
    try:
        me = lcu.get("/lol-summoner/v1/current-summoner")
    except LCUError as exc:
        print("无法连接客户端:", exc)
        print("若客户端已启动, 请把 LeagueClientUx.exe 的进程命令行或安装目录告诉助手。")
        return 1
    print("\n【current-summoner 当前召唤师】")
    print(json.dumps(me, ensure_ascii=False, indent=2)[:1500])

    phase = lcu.get("/lol-gameflow/v1/gameflow-phase")
    print("\n【当前阶段 gameflow-phase】", phase)

    def _dump_detail(detail: dict, tag: str = "match detail") -> None:
        """打印对局明细结构(国服结算 10 人名单可能在这里)。"""
        print(f"\n【{tag} 顶层字段】", list(detail.keys()))
        ids = detail.get("participantIdentities") or []
        parts = detail.get("participants") or []
        print("participantIdentities 数:", len(ids), "| participants 数:", len(parts))
        if ids:
            print("participantIdentities[0] =",
                  json.dumps(ids[0], ensure_ascii=False, default=str)[:1600])
        if parts:
            print("participants[0] =",
                  json.dumps(parts[0], ensure_ascii=False, default=str)[:1600])
        dteams = detail.get("teams") or []
        if dteams:
            print("detail teams[0] keys =", list(dteams[0].keys()))
            print("detail teams[0] =",
                  json.dumps(dteams[0], ensure_ascii=False, default=str)[:900])

    def _fetch_latest_detail():
        """取自己最近一局的对局明细(大厅/结算都可用), 返回 (gid, detail) 或 (None, None)。"""
        if not (me and me.get("puuid")):
            return None, None
        try:
            games = lcu.get(f"/lol-match-history/v1/products/lol/{me['puuid']}/matches",
                            params={"begIndex": 0, "endIndex": 1})
            gid = ((games.get("games") or {}).get("games") or [{}])[0].get("gameId")
            if not gid:
                return None, None
            return gid, lcu.get(f"/lol-match-history/v1/products/lol/{me['puuid']}/matches/{gid}")
        except Exception as exc:
            print("对局明细读取失败:", str(exc)[:200])
            return None, None

    if phase == "ChampSelect":
        session = lcu.get("/lol-champ-select/v1/session")
        if not isinstance(session, dict):
            print("session 读取异常:", str(session)[:300])
            return 0
        print("\n【session 顶层字段】", list(session.keys()))
        print("localPlayerCellId =", session.get("localPlayerCellId"))
        for i, m in enumerate(session.get("myTeam") or []):
            print(f"\nmyTeam[{i}] =", json.dumps(m, ensure_ascii=False, default=str)[:900])
        enemy = (session.get("enemyTeam") or [])
        if enemy:
            print("\nenemyTeam[0] =", json.dumps(enemy[0], ensure_ascii=False, default=str)[:900])
        # 用 summonerId 反查名字/补 ID 的通道是否可用
        local_cell = session.get("localPlayerCellId")
        for m in session.get("myTeam") or []:
            if m.get("cellId") == local_cell or not m.get("summonerId"):
                continue
            try:
                sm = lcu.get(f"/lol-summoner/v1/summoners/{m['summonerId']}")
                print("\nsummoners/{summonerId} 返回 =", json.dumps(sm, ensure_ascii=False, default=str)[:700])
            except Exception as exc:
                print("\nsummoners/{summonerId} 不可用:", str(exc)[:200])
            break
        # 战绩回查通道是否可用(结算时给对手补稳定 ID 用)
        try:
            if me and me.get("puuid"):
                games = lcu.get(f"/lol-match-history/v1/products/lol/{me['puuid']}/matches",
                                params={"begIndex": 0, "endIndex": 1})
                gid = ((games.get("games") or {}).get("games") or [{}])[0].get("gameId")
                print("\nmatch-history 战绩回查可用, 最近 gameId =", gid)
        except Exception as exc:
            print("\nmatch-history 战绩回查不可用(不影响核心功能):", str(exc)[:200])
    elif phase == "EndOfGame":
        import time as _t
        block = None
        # 结算数据可能晚一拍才完整, 短暂重试(最多约 6 秒)
        for _ in range(7):
            try:
                b = lcu.get("/lol-end-of-game/v1/eog-stats-block")
            except LCUError:
                _t.sleep(0.8)
                continue
            if isinstance(b, dict):
                block = b
                total = sum(len((t.get("participants") or [])) for t in (b.get("teams") or []))
                if total:
                    break
            _t.sleep(0.8)
        if not isinstance(block, dict):
            print("eog-stats-block 读取异常")
            return 0
        print("\n【eog-stats-block 顶层字段】", list(block.keys()))
        print("gameId =", block.get("gameId"), "| queueType =", block.get("queueType"),
              "| gameMode =", block.get("gameMode"))
        teams = block.get("teams") or []
        for ti, team in enumerate(teams):
            ps = team.get("participants") or []
            print(f"\nteams[{ti}] keys = {list(team.keys())}")
            print(f"teams[{ti}]: teamId={team.get('teamId')} win={team.get('win')} 人数={len(ps)}")
            if ps:
                print("participants[0] =", json.dumps(ps[0], ensure_ascii=False, default=str)[:1600])
        lp = block.get("localPlayer")
        print("\n【localPlayer】 =", json.dumps(lp, ensure_ascii=False, default=str)[:1800])
        # 国服 teams 常为空, 真正 10 人名单大概率在对局明细里, 打印结构确认
        if lp and isinstance(lp, dict) and lp.get("gameId"):
            _dump_detail(lcu.get(f"/lol-match-history/v1/products/lol/{me['puuid']}/matches/{lp['gameId']}"),
                         tag="对局明细(以 localPlayer.gameId 取)")
        else:
            gid, detail = _fetch_latest_detail()
            if detail:
                _dump_detail(detail, tag=f"对局明细(gameId={gid})")
    else:
        print(f"\n当前在大厅/其他阶段({phase})——连接与召唤师信息已验证；")
        print("正在尝试读取“最近一局”对局明细以校准结算字段……")
        gid, detail = _fetch_latest_detail()
        if detail:
            _dump_detail(detail, tag=f"最近一局对局明细(gameId={gid})")
        else:
            print("暂无最近对局(或对局尚未入库)。可打完一局后再跑本命令。")
    return 0


# ====================================================================== 运行诊断
def run_diag() -> int:
    """导出最近运行日志 + 客户端当前状态(卡住后直接跑这个, 把输出发我)。"""
    from lol_blacklist import applog

    print("=" * 60)
    print("运行诊断 --diag")
    print("=" * 60)
    try:
        from lol_blacklist.lcu import LCUError, RealLCU
        lcu = RealLCU()
        try:
            print("当前阶段:", lcu.get("/lol-gameflow/v1/gameflow-phase", timeout=3))
        except Exception as exc:
            print("当前阶段: 读取失败 -", exc)
        for name, path in (("结算接口", "/lol-end-of-game/v1/eog-stats-block"),
                           ("当前召唤师", "/lol-summoner/v1/current-summoner")):
            try:
                data = lcu.get(path, timeout=3)
                if isinstance(data, dict):
                    teams = data.get("teams") or []
                    total = sum(len(t.get("players") or t.get("participants") or [])
                                for t in teams if isinstance(t, dict))
                    print(f"{name}: 可用 (teams={len(teams)} players={total})"
                          if teams else f"{name}: 可用 (无 teams)")
                else:
                    print(f"{name}: 返回 {str(data)[:80]}")
            except Exception as exc:
                print(f"{name}: 不可用 - {str(exc)[:100]}")
    except Exception as exc:
        print("客户端探测失败:", exc)

    print("\n【最近日志 (logs/app.log)】")
    print(applog.tail(120))
    print(f"\n日志文件: {applog.log_path()}")
    return 0


# ====================================================================== 无界面自测
class _Recorder:
    def __init__(self):
        self.hits: list = []
        self.eogs: list = []
        self.status: list[str] = []
        self.eog_status: list = []

    def set_status(self, text: str) -> None:
        self.status.append(text)

    def notify(self, title: str, msg: str) -> None:
        pass

    def on_eog_status(self, *, state: str, message: str = "") -> None:
        self.eog_status.append((state, message))

    def show_hit(self, rows: list[dict], me_name: str = "我") -> None:
        self.hits.append((rows, me_name))

    def show_eog(self, players: list[dict], game_id=None, my_win=None) -> None:
        self.eogs.append((players, game_id, my_win))


def run_selftest() -> int:
    from lol_blacklist.blacklist import Blacklist, parse_bulk_ids
    from lol_blacklist.events import BlacklistEngine
    from lol_blacklist.lcu import LCUError
    from lol_blacklist.mock_server import FakeLCU

    checks = []

    def check(name: str, cond: bool) -> None:
        checks.append((name, cond))
        print(("  PASS  " if cond else "  FAIL  ") + name)

    class SlowSession(FakeLCU):
        """模拟进选人瞬间 session 尚未填充(前两次读为空)。"""

        def __init__(self):
            super().__init__()
            self._calls = 0

        def get(self, path, params=None, timeout=5.0):
            if path == "/lol-champ-select/v1/session" and self.phase == "ChampSelect":
                self._calls += 1
                if self._calls <= 2:
                    return {"localPlayerCellId": 0, "myTeam": []}
            return super().get(path, params, timeout)

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        db = Blacklist(Path(tmp) / "t.json")
        a = db.add(puuid="p1", summoner_id=11, display_name="演员A", notes="挂机")
        b = db.add(display_name="演员B")
        check("新增两条", db.count() == 2)
        again = db.add(puuid="p1", summoner_id=11, display_name="演员A改名了")
        check("同 puuid 判重并合并名字", again["id"] == a["id"] and again["display_name"] == "演员A")
        check("按 summoner_id 命中", db.find_by_identity(None, 11)["id"] == a["id"])
        check("名字忽略大小写", db.find_by_identity(display_name="演员b")["id"] == b["id"])
        db.register_hit(a["id"])
        check("命中计数 +1", db.get(a["id"])["hit_count"] == 1)
        db.update_notes(a["id"], "送人头")
        check("改备注", db.get(a["id"])["notes"] == "送人头")
        db.delete(b["id"])
        check("删除", db.count() == 1)

        # JSON 持久化: 重建实例能读回
        db2 = Blacklist(Path(tmp) / "t.json")
        check("重启读回持久化数据", db2.count() == 1 and db2.get(a["id"])["notes"] == "送人头")

        # 损坏容错: 坏文件转 .bad, 空库启动不崩
        corrupt = Path(tmp) / "corrupt.json"
        corrupt.write_text("{这不是合法JSON", encoding="utf-8")
        db3 = Blacklist(corrupt)
        check("损坏文件容错空库启动", db3.count() == 0)
        check("损坏文件已备份为 .bad", Path(str(corrupt) + ".bad").exists())

        from lol_blacklist.mock_server import DEMO_SEED
        db = Blacklist(Path(tmp) / "e.json")
        for puuid, sid, name in DEMO_SEED:
            db.add(puuid=puuid, summoner_id=sid, display_name=name, notes="自测种子")

        rec = _Recorder()
        fake = FakeLCU()
        engine = BlacklistEngine(fake, db, rec, debug=False)
        engine.session_recheck_delay = 0  # 自测不等二次核对
        engine.eog_async = False          # 自测同步抓取, 便于断言

        fake.set_phase("ChampSelect")
        engine.poll_once()
        check("选人阶段触发命中回调", len(rec.hits) == 1)
        check("命中 2 位预置黑名单", len(rec.hits[0][0]) == 2)
        check("命中后计数为 1", all(r["hit_count"] == 1 for r in rec.hits[0][0]))

        # 同一局内重复检测(未来复查/重试)不应重复 +1
        engine._on_champ_select()
        check("同一次选人内重复检测不重复计数",
              len(rec.hits) >= 2 and all(r["hit_count"] == 1 for r in rec.hits[-1][0]))

        db.add(puuid="puuid-flame-3002", summoner_id=3002, display_name="远古喷子", notes="自测拉黑")

        fake.set_phase("EndOfGame")
        engine.poll_once()
        check("结算回调已触发", len(rec.eogs) == 1)
        players = rec.eogs[0][0]
        check("结算名单 10 人", len(players) == 10)
        check("本队 5 人(我方标记)", sum(1 for p in players if p["is_me_team"]) == 5)
        check("自己标记正确", sum(1 for p in players if p["is_me"]) == 1)
        check("黑名单标记正确(2 种子+1 新拉黑)",
              sum(1 for p in players if p["blacklisted"]) == 3)

        hits_before = len(rec.hits)   # 上一局(含同局复查)的检测次数
        fake.set_phase("ChampSelect")
        engine.poll_once()
        check("再次选人再次命中", len(rec.hits) == hits_before + 1)
        check("命中计数累计为 2", all(r["hit_count"] == 2 for r in rec.hits[-1][0]))

        fake.set_phase("None")
        try:
            fake.get("/lol-champ-select/v1/session")
            check("非选人阶段 session 应 404", False)
        except LCUError:
            check("非选人阶段 session 应 404", True)

        # 进选人瞬间 session 未就绪(前两次为空) → 应重试并最终完成检测
        db3 = Blacklist(Path(tmp) / "slow.json")
        for puuid, sid, name in DEMO_SEED:
            db3.add(puuid=puuid, summoner_id=sid, display_name=name, notes="延迟就绪自测")
        rec3 = _Recorder()
        slow = SlowSession()
        eng3 = BlacklistEngine(slow, db3, rec3, debug=False)
        eng3.session_recheck_delay = 0
        eng3.eog_async = False
        eng3.session_wait_seconds = 5
        slow.set_phase("ChampSelect")
        eng3.poll_once()
        check("session 延迟就绪仍能完成检测",
              len(rec3.hits) == 1 and len(rec3.hits[0][0]) == 2)

        # 结算接口持续 404/不可用 → 应降级用"选人快照"兜底(至少本队 5 人可拉黑)
        class NoEog(FakeLCU):
            def get(self, path, params=None, timeout=5.0):
                if path.startswith("/lol-end-of-game/") or path.startswith("/lol-match-history/"):
                    raise LCUError("LCU 404: " + path)
                return super().get(path, params, timeout)

        db4 = Blacklist(Path(tmp) / "noeog.json")
        rec4 = _Recorder()
        noeog = NoEog()
        eng4 = BlacklistEngine(noeog, db4, rec4, debug=False)
        eng4.session_recheck_delay = 0
        eng4.eog_async = False
        eng4.eog_fast_window = 0.3
        eng4.eog_fast_interval = 0.1
        eng4.eog_complete_timeout = 0.4
        eng4.eog_slow_interval = 0.1
        noeog.set_phase("ChampSelect")
        eng4.poll_once()
        noeog.set_phase("EndOfGame")
        eng4.poll_once()
        check("结算接口异常时用选人快照兜底",
              len(rec4.eogs) == 1 and len(rec4.eogs[0][0]) == 5)
        check("兜底名单含自己且标记为我方",
              sum(1 for p in rec4.eogs[0][0] if p["is_me"]) == 1
              and all(p["is_me_team"] for p in rec4.eogs[0][0]))

        # 结算阶段到达即触发(PreEndOfGame 就应开始抓, 不再只等 EndOfGame)
        db5 = Blacklist(Path(tmp) / "pre.json")
        rec5 = _Recorder()
        pre = FakeLCU()
        eng5 = BlacklistEngine(pre, db5, rec5, debug=False)
        eng5.session_recheck_delay = 0
        eng5.eog_async = False
        eng5.eog_fast_window = 0.3
        eng5.eog_fast_interval = 0.1
        eng5.eog_complete_timeout = 0.4
        eng5.eog_slow_interval = 0.1
        pre.set_phase("ChampSelect")
        eng5.poll_once()
        pre.set_phase("PreEndOfGame")
        eng5.poll_once()
        check("PreEndOfGame 阶段即开始抓取结算",
              rec5.eog_status and rec5.eog_status[0][0] == "fetching" and len(rec5.eogs) == 1)

        # ① 结算数据脏(teams/players 混入 None) → 解析不许崩, 线程要活着
        class DirtyEog(FakeLCU):
            def get(self, path, params=None, timeout=5.0):
                if path == "/lol-end-of-game/v1/eog-stats-block" and self.phase == "EndOfGame":
                    block = super().get(path, params, timeout)
                    teams = block.get("teams") or []
                    if teams:
                        # 演示数据用 participants 字段; 混入脏数据: 列表含 None + 队伍含 None
                        teams[0]["participants"] = [None] + (teams[0].get("participants") or [])
                        teams.append(None)
                    return block
                return super().get(path, params, timeout)

        db6 = Blacklist(Path(tmp) / "dirty.json")
        rec6 = _Recorder()
        dirty = DirtyEog()
        eng6 = BlacklistEngine(dirty, db6, rec6, debug=False)
        eng6.session_recheck_delay = 0
        eng6.eog_async = False
        eng6.eog_fast_window = 0.3
        eng6.eog_fast_interval = 0.1
        eng6.eog_complete_timeout = 0.3
        eng6.eog_slow_interval = 0.1
        dirty.set_phase("ChampSelect")
        eng6.poll_once()
        dirty.set_phase("EndOfGame")
        eng6.poll_once()
        check("结算脏数据不崩溃且仍出名单",
              len(rec6.eogs) == 1 and len(rec6.eogs[0][0]) == 10 and rec6.eogs[0][2] is True)

        # ② 先兜底后补齐: 前几次 eog 404, 之后成功 → 应先后发布两次, 最终 10 人
        class LateEog(FakeLCU):
            def __init__(self):
                super().__init__()
                self.eog_calls = 0

            def get(self, path, params=None, timeout=5.0):
                if path == "/lol-end-of-game/v1/eog-stats-block" and self.phase == "EndOfGame":
                    self.eog_calls += 1
                    if self.eog_calls <= 8:      # 快速窗口内始终拿不到 → 触发兜底
                        raise LCUError("LCU 404: eog not ready")
                return super().get(path, params, timeout)

        db7 = Blacklist(Path(tmp) / "late.json")
        rec7 = _Recorder()
        late = LateEog()
        eng7 = BlacklistEngine(late, db7, rec7, debug=False)
        eng7.session_recheck_delay = 0
        eng7.eog_async = False
        eng7.eog_fast_window = 0.2      # 快速窗口内拿不到 → 先兜底
        eng7.eog_fast_interval = 0.05
        eng7.eog_complete_timeout = 5.0  # 之后仍会继续补齐
        eng7.eog_slow_interval = 0.05
        late.set_phase("ChampSelect")
        eng7.poll_once()
        late.set_phase("EndOfGame")
        eng7.poll_once()
        check("先兜底出名单(不必等完整数据)",
              len(rec7.eogs) >= 1 and len(rec7.eogs[0][0]) == 5)
        check("后台补齐后刷新为完整 10 人",
              len(rec7.eogs) >= 2 and len(rec7.eogs[-1][0]) == 10)
        check("补齐完成后状态为 complete", eng7.eog_state == "complete")

        # 对局历史: 留存 / 同局去重更新 / 相遇计数 / 裁剪 / 删除清空 / 损坏容错
        from lol_blacklist.history import History
        hist = History(Path(tmp) / "hist.json", max_games=3)
        plist = [{"name": "A", "puuid": "pA", "summoner_id": 1, "is_me": False,
                  "is_me_team": True, "champion": "安妮", "kda": "1/2/3"},
                 {"name": "B", "puuid": "pB", "summoner_id": 2, "is_me": False,
                  "is_me_team": False, "champion": "奥拉夫", "kda": "2/2/2"}]
        g1 = hist.add_game(game_id=111, mode="CLASSIC", my_win=True, players=plist, source="eog")
        check("历史留存一局", hist.count() == 1 and bool(g1) and g1["no"] == 1)
        hist.add_game(game_id=111, mode="CLASSIC", my_win=True, players=plist[:1], source="eog")
        check("同一 gameId 视为补齐不新增",
              hist.count() == 1 and len(hist.games()[0]["players"]) == 1)
        hist.add_game(game_id=222, mode="ARAM", my_win=False, players=plist, source="eog")
        hist.add_game(game_id=333, mode="ARAM", my_win=False, players=plist, source="eog")
        hist.add_game(game_id=444, mode="ARAM", my_win=False, players=plist, source="snapshot")
        gids = [str(g["game_id"]) for g in hist.games()]
        check("超出容量自动裁剪最旧", hist.count() == 3 and "111" not in gids)
        a_players = [p for g in hist.games() for p in g["players"] if p["name"] == "A"]
        check("相遇次数统计正确", bool(a_players) and a_players[0]["meet"] == 3)
        check("按玩家搜索历史", len(hist.games(keyword="A")) == 3)
        newest_no = hist.games()[0]["no"]
        check("删除单局", hist.delete(newest_no) and hist.count() == 2)
        check("清空历史", hist.clear() == 2 and hist.count() == 0)

        bad_hist = Path(tmp) / "badhist.json"
        bad_hist.write_text("{坏文件", encoding="utf-8")
        h2 = History(bad_hist, max_games=10)
        check("历史损坏容错空库启动",
              h2.count() == 0 and Path(str(bad_hist) + ".bad").exists())

        # 引擎结算后应自动把本局写入历史
        db8 = Blacklist(Path(tmp) / "hist_engine.json")
        rec8 = _Recorder()
        fake8 = FakeLCU()
        eng8 = BlacklistEngine(fake8, db8, rec8, debug=False)
        eng8.session_recheck_delay = 0
        eng8.eog_async = False
        fake8.set_phase("ChampSelect")
        eng8.poll_once()
        fake8.set_phase("EndOfGame")
        eng8.poll_once()
        check("引擎结算后自动留存历史",
              eng8.history is not None and eng8.history.count() == 1
              and len(eng8.history.games()[0]["players"]) == 10)

        # 手动批量拉黑: 解析多种 ID 形态 + 批量写入统计
        bulk_text = ("张三\n李四#1234, 15915932072；"
                     "f3c15f0d-7592-57c2-90d8-4e4c5a36a3c0\n张三\n\n  \n")
        entries = parse_bulk_ids(bulk_text)
        check("批量解析: 去重后 4 条", len(entries) == 4)
        check("批量解析: 名字#TAG 拆分",
              entries[1]["name"] == "李四" and entries[1]["tagline"] == "1234")
        check("批量解析: 纯数字视为数字ID",
              entries[2]["summoner_id"] == 15915932072 and entries[2]["name"] is None)
        check("批量解析: puuid 形态识别",
              (entries[3]["puuid"] or "").startswith("f3c15f0d") and entries[3]["name"] is None)
        check("批量解析: 名字形态", entries[0]["name"] == "张三")

        bulk_db = Blacklist(Path(tmp) / "bulk.json")
        first = bulk_db.add_many(entries, notes="孤儿出装")
        check("批量写入: 新增 4 条",
              len(first["added"]) == 4 and len(first["updated"]) == 0
              and bulk_db.count() == 4)
        check("批量写入: 备注已带上",
              all(r["notes"] == "孤儿出装" for r in first["added"]))
        second = bulk_db.add_many(entries, notes="开送")
        check("批量写入: 重复提交只更新不新增",
              len(second["added"]) == 0 and len(second["updated"]) == 4
              and bulk_db.count() == 4)
        check("批量写入: 备注追加合并",
              "开送" in (bulk_db.find_by_identity(display_name="张三") or {}).get("notes", ""))

        # TXT 文件常见内容: 带行首序号、空行、重复行
        seq_entries = parse_bulk_ids("1. 张三\n2、李四\n3) 王五\n\n12：赵六\n1. 张三\n15915932072")
        check("批量解析: 忽略行首序号",
              [e["name"] for e in seq_entries[:4]] == ["张三", "李四", "王五", "赵六"])
        check("批量解析: 序号清理不影响纯数字ID",
              seq_entries[4]["summoner_id"] == 15915932072)
        check("批量解析: 清理序号后仍正确去重", len(seq_entries) == 5)

        # 设置(存储目录) + 运行时切换: 用临时路径隔离, 不碰真实 %APPDATA% 与项目 data/
        import shutil as _shutil
        from lol_blacklist import settings as _st
        from lol_blacklist.history import History as _History
        _stmp = Path(tempfile.mkdtemp(prefix="lolbl_settings_"))
        _orig_sp, _orig_dd = _st.settings_path, _st.default_storage_dir
        try:
            _st.settings_path = lambda: _stmp / "settings.json"
            _st.default_storage_dir = lambda: _stmp / "default"
            check("设置: 初始为默认目录", _st.is_custom() is False)
            check("设置: 默认目录解析正确", _st.storage_dir() == _stmp / "default")
            check("设置: 写自定义目录成功", _st.set_storage_dir(_stmp / "custom") is True)
            check("设置: is_custom 变 True", _st.is_custom() is True)
            check("设置: 生效目录指向自定义", _st.storage_dir() == _stmp / "custom")
            check("设置: 可恢复默认",
                  _st.set_storage_dir(None) is True and _st.is_custom() is False)

            # 黑名单运行时切换: A(2 条) → B(1 条) 应重新加载 B
            _db = Blacklist(_stmp / "a" / "blacklist.json")
            _db.add(display_name="甲")
            _db.add(display_name="乙")
            _b = _stmp / "b" / "blacklist.json"
            _b.parent.mkdir(parents=True, exist_ok=True)
            _b.write_text('{"next_id": 9, "items": [{"id": 8, "puuid": null, '
                          '"summoner_id": null, "display_name": "丙", "tagline": null, '
                          '"notes": "", "created_at": "", "last_seen_at": null, '
                          '"hit_count": 0}]}', encoding="utf-8")
            check("黑名单: switch_to 重新加载", _db.switch_to(_b) == 1 and _db.count() == 1)
            check("黑名单: switch_to 后可见新库内容",
                  (_db.find_by_identity(display_name="丙") or {}).get("display_name") == "丙")
            check("黑名单: switch_to 后 path 已更新", str(_db.path) == str(_b))

            # 历史运行时切换
            _hist = _History(_stmp / "a" / "blacklist_history.json")
            _new_hist = _stmp / "c" / "blacklist_history.json"
            check("历史: switch_to 空库返回 0", _hist.switch_to(_new_hist) == 0)
            check("历史: switch_to 后 path 已更新", str(_hist.path) == str(_new_hist))
        finally:
            _st.settings_path, _st.default_storage_dir = _orig_sp, _orig_dd
            _shutil.rmtree(_stmp, ignore_errors=True)

    # ---------------------------------------------------------------- LCU 发现
    # 16.19 国服实测: `--remoting-auth-token` 不再是独立参数, 而是被塞在
    # `--tDALauncher=` 的值里(--tDALauncher=--remoting-auth-token=XXX)。
    # 只按 `--` 前缀解析键的写法会永远取不到 token -> "未检测到游戏客户端",
    # 整个工具静默瘫痪(曾连续几天没人发现)。这里把两种形态都锁住。
    from lol_blacklist.lcu import RealLCU, _flag_value_in

    _nested = ["--tDALauncher=--remoting-auth-token=AbC123_-xyz", "--app-port=5854"]
    _a = RealLCU._parse_cmdline(_nested)
    check("LCU: 能从嵌套参数里取出 remoting token",
          _a.get("remoting-auth-token") == "AbC123_-xyz")
    check("LCU: 嵌套形态下 app-port 也取得到", _a.get("app-port") == "5854")

    _sep = ["--tDALauncher", "--remoting-auth-token=Tok9", "--app-port=1234"]
    _b = RealLCU._parse_cmdline(_sep)
    check("LCU: token 作为独立参数(下一项)也能取到",
          _b.get("remoting-auth-token") == "Tok9")
    check("LCU: 独立参数形态下 app-port 也取得到", _b.get("app-port") == "1234")

    _plain = ["--app-port=5854", "--remoting-auth-token=Plain1"]
    check("LCU: 常规形态(独立 --key=value)仍然正常",
          RealLCU._parse_cmdline(_plain).get("remoting-auth-token") == "Plain1")
    check("LCU: 取不到时返回 None, 不瞎猜",
          _flag_value_in(["--nothing=1", "--portable=2"], "remoting-auth-token") is None)

    failed = sum(1 for _, ok in checks if not ok)
    print(f"\n自测完成: {len(checks) - failed}/{len(checks)} 通过")
    return 0 if failed == 0 else 1


# ====================================================================== main
def main() -> int:
    parser = argparse.ArgumentParser(description="LOL 黑名单助手(国服 LCU 本地工具)")
    parser.add_argument("--demo", action="store_true", help="演示模式(内置模拟客户端)")
    parser.add_argument("--debug", action="store_true", help="打印调试日志与原始 JSON 摘要")
    parser.add_argument("--selftest", action="store_true", help="无界面自测(不需游戏/界面)")
    parser.add_argument("--probe", action="store_true", help="真机字段校准: 打印原始 JSON 后退出")
    parser.add_argument("--diag", action="store_true", help="运行诊断: 打印最近日志与客户端状态后退出")
    parser.add_argument("--legacy-gui", action="store_true", help="使用旧版 tkinter 桌面界面")
    parser.add_argument("--port", type=int, default=8765, help="Web 控制台端口(默认 8765)")
    parser.add_argument("--no-browser", action="store_true", help="启动后不自动打开浏览器")
    parser.add_argument("--headless", action="store_true", help="无托盘无浏览器(供脚本/调试)")
    args = parser.parse_args()

    if args.selftest:
        return run_selftest()

    if args.probe:
        return run_probe()

    if args.diag:
        return run_diag()

    missing = _missing_deps()
    if missing:
        msg = ("缺少依赖: " + ", ".join(missing) + "\n"
               f"请先安装:  {sys.executable} -m pip install -r "
               f"{ROOT / 'requirements.txt'}")
        print(msg)
        if paths.is_frozen():      # 打包后没有控制台, 光 print 用户看不到
            fatal_report(msg)
        return 1

    if args.legacy_gui:
        run_legacy_gui(args)
    else:
        run_web(args)
    return 0


if __name__ == "__main__":
    # 兜住所有未预期异常: 打包成无控制台的 exe 后, 异常会静默消失,
    # 用户只会看到"双击了但没反应"。这里改成弹窗 + 写日志。
    try:
        rc = main()
    except SystemExit:
        raise
    except BaseException:
        import traceback
        fatal_report("程序启动/运行失败:\n\n" + traceback.format_exc())
        rc = 1
    sys.exit(rc)
