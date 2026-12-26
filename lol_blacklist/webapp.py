"""FastAPI 本地 Web 控制台。

单页面控制台(assets/webui.html) + 一组轻量 JSON 接口 + SSE 实时事件流。
所有数据只在本机 127.0.0.1 上流动。
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import threading
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel

from . import applog
from . import paths
from . import settings as appsettings
from .blacklist import Blacklist, parse_bulk_ids
from .broadcast import Broadcaster

# 页面文件: 优先项目里的(改 UI 不用重新打包 exe), 找不到再用打进 exe 的那份
WEBUI_FILE = paths.resource("assets/webui.html")
PHASE_ZH = {
    "None": "空闲",
    "Lobby": "大厅",
    "Matchmaking": "匹配中",
    "ReadyCheck": "准备确认",
    "ChampSelect": "选人中",
    "GameStart": "进入游戏",
    "InProgress": "对局中",
    "Reconnect": "重连中",
    "WaitingForStats": "结算中",
    "PreEndOfGame": "结算中",
    "EndOfGame": "结算",
    "FailedToLaunch": "启动失败",
    "TerminatedInError": "异常终止",
}


class BlacklistIn(BaseModel):
    puuid: Optional[str] = None
    summoner_id: Optional[int] = None
    name: Optional[str] = None
    notes: str = ""


class BlacklistPatch(BaseModel):
    notes: Optional[str] = None


class BlacklistBulkIn(BaseModel):
    text: str = ""
    notes: str = ""


class DemoPhase(BaseModel):
    phase: str


class StorageIn(BaseModel):
    dir: str = ""
    migrate: bool = True


class OpenIn(BaseModel):
    which: str = "data"


def create_app(repo: Blacklist, broadcaster: Broadcaster, engine, demo: bool = False) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        await broadcaster.start()
        yield

    app = FastAPI(title="LOL 黑名单助手", lifespan=lifespan, docs_url=None, redoc_url=None)

    # ------------------------------------------------------------------ 页面
    def _ui_version() -> str:
        """页面版本 = webui.html 的修改时间(用于确认浏览器是否加载了最新页面)。"""
        try:
            return datetime.fromtimestamp(WEBUI_FILE.stat().st_mtime).strftime("%m-%d %H:%M")
        except Exception:
            return "unknown"

    @app.get("/", include_in_schema=False)
    def index():
        # 禁用缓存: 否则浏览器会继续用旧页面, 看不到新功能/新入口
        return FileResponse(WEBUI_FILE, media_type="text/html",
                            headers={"Cache-Control": "no-store, must-revalidate",
                                     "Pragma": "no-cache"})

    # ------------------------------------------------------------------ 状态/事件
    @app.get("/api/state")
    def api_state():
        return {
            "connected": bool(engine.connected),
            "phase": engine.phase,
            "phase_zh": PHASE_ZH.get(engine.phase or "", engine.phase or ""),
            "me": engine.me_name,
            "status": "运行中",
            "demo": demo,
            "lcu": engine.lcu_status() if hasattr(engine, "lcu_status") else "",
            "version": _ui_version(),
            "ts": None,
        }

    @app.get("/api/feed")
    def api_feed(limit: int = Query(30, ge=1, le=200)):
        return broadcaster.recent(limit)

    @app.get("/api/last-eog")
    def api_last_eog():
        data = engine.last_game_data
        payload = {"game_id": None, "my_win": None, "players": []}
        if data:
            payload.update({"game_id": data.get("game_id"), "my_win": data.get("my_win"),
                            "players": data.get("players", [])})
        # 结算获取状态: 前端轮询时也能显示"获取中/已兜底/已完整/失败"
        payload["status"] = getattr(engine, "eog_state", "idle")
        payload["message"] = getattr(engine, "eog_message", "")
        return payload

    @app.get("/api/logs")
    def api_logs(tail: int = Query(120, ge=1, le=1000)):
        return {"lines": applog.tail(tail).splitlines()}

    # ------------------------------------------------------------------ 对局历史
    @app.get("/api/history")
    def api_history(limit: int = Query(200, ge=1, le=500), q: str = ""):
        hist = getattr(engine, "history", None)
        if hist is None:
            return {"games": [], "count": 0, "max": 0}
        games = hist.games(limit=limit, keyword=q.strip() or None)
        # 注入当前黑名单状态(一次建索引, 避免逐人查询)
        idx: dict = {}
        for r in repo.all():
            if r.get("puuid"):
                idx[("p", r["puuid"])] = r
            if r.get("summoner_id"):
                idx[("s", int(r["summoner_id"]))] = r
            if r.get("display_name"):
                idx[("n", str(r["display_name"]).casefold())] = r
        for g in games:
            for p in g.get("players") or []:
                row = None
                if p.get("puuid"):
                    row = idx.get(("p", p["puuid"]))
                if row is None and p.get("summoner_id"):
                    row = idx.get(("s", int(p["summoner_id"])))
                if row is None and p.get("name"):
                    row = idx.get(("n", str(p["name"]).casefold()))
                p["blacklisted"] = bool(row)
                p["blacklist_id"] = row["id"] if row else None
                p["notes"] = (row or {}).get("notes") or ""
        return {"games": games, "count": hist.count(), "max": hist.max_games}

    @app.delete("/api/history/{no}")
    def api_history_delete(no: int):
        hist = getattr(engine, "history", None)
        if hist is None or not hist.delete(no):
            raise HTTPException(404, "对局不存在")
        return {"ok": True}

    @app.post("/api/history/clear")
    def api_history_clear():
        hist = getattr(engine, "history", None)
        return {"ok": True, "removed": hist.clear() if hist else 0}

    @app.post("/api/history/backfill")
    def api_history_backfill(max_games: int = Query(20, ge=1, le=50)):
        """补录"程序没在运行时打的局"(读客户端本地对局历史)。

        列表拿 gameId → 对本地缺失的逐个取明细(完整 10 人) → 写入历史。
        """
        fn = getattr(engine, "backfill_history", None)
        if fn is None:
            raise HTTPException(503, "当前引擎不支持补录")
        try:
            return fn(max_games)
        except Exception as exc:
            raise HTTPException(500, f"补录失败: {exc}") from exc

    @app.get("/events")
    async def sse():
        async def gen():
            try:
                async for ev in broadcaster.subscribe():
                    payload = json.dumps(ev, ensure_ascii=False, default=str)
                    yield f"event: msg\ndata: {payload}\n\n"
            except asyncio.CancelledError:
                pass

        return StreamingResponse(gen(), media_type="text/event-stream", headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        })

    # ------------------------------------------------------------------ 黑名单
    def _recheck_champ_select() -> None:
        """黑名单变了就立刻重查队友面板(仅选人阶段有效), 不阻塞当前请求。

        不这么做的话, 面板会一直显示旧结果: 刚把某个队友拉黑, 那一行还写着"安全",
        要等下一次阶段变化才更新。
        """
        fn = getattr(engine, "request_recheck", None)
        if fn is None:
            return
        try:
            fn()
        except Exception as exc:
            applog.write("blacklist", f"触发队友重查失败: {exc}")

    @app.get("/api/blacklist")
    def api_blacklist(q: str = ""):
        return repo.all(q.strip() or None)

    @app.post("/api/blacklist")
    def api_blacklist_add(body: BlacklistIn):
        if not body.name and not body.puuid and not body.summoner_id:
            raise HTTPException(400, "至少需要 名字 / puuid / summoner_id 之一")
        row = repo.add(puuid=body.puuid, summoner_id=body.summoner_id,
                       display_name=body.name or None, notes=body.notes)
        applog.write("blacklist", f"新增 id={row['id']} name={row.get('display_name')!r} "
                                  f"puuid={row.get('puuid')} sid={row.get('summoner_id')} "
                                  f"notes={row.get('notes')!r}")
        broadcaster.push({"type": "blacklist", "action": "add", "row": row})
        _recheck_champ_select()
        return row

    @app.post("/api/blacklist/bulk")
    def api_blacklist_bulk(body: BlacklistBulkIn):
        """手动批量拉黑: 粘贴多行 ID 文本 + 统一原因。"""
        entries = parse_bulk_ids(body.text)
        if not entries:
            raise HTTPException(400, "没有解析到有效 ID(支持 名字 / 名字#TAG / puuid / 数字ID)")
        result = repo.add_many(entries, notes=(body.notes or "").strip())
        counts = {"parsed": len(entries), "added": len(result["added"]),
                  "updated": len(result["updated"]), "failed": len(result["failed"])}
        applog.write("blacklist", f"批量添加: {counts} reason={body.notes!r}")
        broadcaster.push({"type": "blacklist", "action": "bulk", **counts})
        _recheck_champ_select()
        return {"counts": counts, "rows": result["added"] + result["updated"],
                "added": result["added"], "updated": result["updated"],
                "failed": result["failed"]}

    @app.patch("/api/blacklist/{entry_id}")
    def api_blacklist_patch(entry_id: int, body: BlacklistPatch):
        row = repo.get(entry_id)
        if not row:
            raise HTTPException(404, "条目不存在")
        if body.notes is not None:
            repo.update_notes(entry_id, body.notes)
        row = repo.get(entry_id)
        applog.write("blacklist", f"改备注 id={entry_id} notes={row.get('notes')!r}")
        broadcaster.push({"type": "blacklist", "action": "update", "row": row})
        return row

    @app.delete("/api/blacklist/{entry_id}")
    def api_blacklist_delete(entry_id: int):
        row = repo.get(entry_id)
        if not row:
            raise HTTPException(404, "条目不存在")
        repo.delete(entry_id)
        applog.write("blacklist", f"删除 id={entry_id} name={row.get('display_name')!r}")
        broadcaster.push({"type": "blacklist", "action": "delete", "id": entry_id})
        _recheck_champ_select()
        return {"ok": True}

    # ------------------------------------------------------------------ 设置(数据目录等)
    def _hist_path_for(data_file: Path) -> Path:
        """历史文件名跟随数据文件名: blacklist.json → blacklist_history.json"""
        return data_file.parent / f"{data_file.stem}_history.json"

    def _settings_info() -> dict:
        data_file = Path(repo.path)
        hist = getattr(engine, "history", None)
        hist_file = Path(hist.path) if hist is not None else _hist_path_for(data_file)
        return {
            "storage_dir": str(data_file.parent),
            "data_file": str(data_file),
            "history_file": str(hist_file),
            "log_file": str(applog.log_path()),
            "config_file": str(appsettings.settings_path()),
            "default_dir": str(appsettings.default_storage_dir()),
            "is_custom": appsettings.is_custom(),
            "writable": appsettings.is_writable(data_file.parent),
            "count": repo.count(),
            "history_count": (hist.count() if hist is not None else 0),
        }

    @app.get("/api/settings")
    def api_settings():
        return _settings_info()

    def _switch_storage(new_dir: Path, migrate: bool) -> dict:
        """切换数据目录(可选把现有数据复制过去)。返回 {copied, kept_existing}。

        迁移只"复制不覆盖": 目标已有同名文件时保留目标文件, 并回报给界面。
        """
        data_file = Path(repo.path)
        hist = getattr(engine, "history", None)
        new_data = new_dir / data_file.name
        new_hist = new_dir / _hist_path_for(data_file).name
        copied: list[str] = []
        kept: list[str] = []
        if migrate:
            pairs = [(data_file, new_data)]
            if hist is not None:
                pairs.append((Path(hist.path), new_hist))
            for src, dst in pairs:
                try:
                    if not (src and src.exists() and src.resolve() != dst.resolve()):
                        continue
                    if dst.exists():
                        kept.append(dst.name)
                    else:
                        shutil.copy2(src, dst)
                        copied.append(dst.name)
                except Exception as exc:
                    applog.write("settings", f"迁移失败 {src} → {dst}: {exc}")
        repo.switch_to(new_data)
        if hist is not None:
            hist.switch_to(new_hist)
        return {"copied": copied, "kept_existing": kept}

    @app.post("/api/settings/storage")
    def api_settings_storage(body: StorageIn):
        raw = (body.dir or "").strip().strip('"').strip("'")
        if not raw:
            raise HTTPException(400, "请填写目录路径")
        new_dir = Path(os.path.expandvars(os.path.expanduser(raw)))
        if not appsettings.is_writable(new_dir):
            raise HTTPException(400, f"目录不可写或无法创建: {new_dir}")
        r = _switch_storage(new_dir, bool(body.migrate))
        saved = appsettings.set_storage_dir(new_dir)
        applog.write("settings", f"数据目录 → {new_dir} (migrate={body.migrate}, "
                                 f"copied={r['copied']}, kept={r['kept_existing']}, "
                                 f"saved={saved})")
        broadcaster.push({"type": "settings", "action": "storage"})
        return {"ok": True, "saved": saved, **r, **_settings_info()}

    @app.post("/api/settings/storage/reset")
    def api_settings_storage_reset():
        default_dir = appsettings.default_storage_dir()
        r = _switch_storage(default_dir, migrate=True)
        saved = appsettings.set_storage_dir(None)
        applog.write("settings", f"恢复默认数据目录 → {default_dir} (saved={saved})")
        broadcaster.push({"type": "settings", "action": "reset"})
        return {"ok": True, "saved": saved, **r, **_settings_info()}

    @app.post("/api/settings/open")
    def api_settings_open(body: OpenIn):
        which = (body.which or "data").lower()
        data_file = Path(repo.path)
        hist = getattr(engine, "history", None)
        targets = {
            "data": data_file.parent,
            "history": (Path(hist.path).parent if hist is not None else data_file.parent),
            "logs": applog.log_path().parent,
            "config": appsettings.settings_path().parent,
        }
        target = targets.get(which, data_file.parent)
        try:
            target.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass
        if not target.exists():
            raise HTTPException(404, f"目录不存在: {target}")
        try:
            if hasattr(os, "startfile"):
                os.startfile(str(target))        # Windows: 资源管理器打开
            else:
                import subprocess
                import sys as _sys
                opener = "open" if _sys.platform == "darwin" else "xdg-open"
                subprocess.Popen([opener, str(target)])
        except Exception as exc:
            raise HTTPException(500, f"打开目录失败: {exc}")
        return {"ok": True, "path": str(target)}

    _pick_lock = threading.Lock()

    @app.post("/api/settings/pick-dir")
    def api_settings_pick_dir():
        """弹出系统文件夹选择框(本机程序才可行), 返回所选路径。

        在独立线程里跑 tkinter(本机应用, 不会阻塞其他请求), 并加锁避免多开。
        """
        if not _pick_lock.acquire(blocking=False):
            return {"ok": False, "path": None, "error": "已有选择框打开"}
        try:
            result: dict[str, Any] = {"path": None, "error": None}

            def _run() -> None:
                try:
                    import tkinter as tk
                    from tkinter import filedialog
                    root = tk.Tk()
                    root.withdraw()
                    try:
                        root.attributes("-topmost", True)
                    except Exception:
                        pass
                    picked = filedialog.askdirectory(
                        title="选择黑名单数据目录",
                        initialdir=str(Path(repo.path).parent))
                    root.destroy()
                    result["path"] = picked or None
                except Exception as exc:
                    result["error"] = str(exc)

            t = threading.Thread(target=_run, daemon=True)
            t.start()
            t.join(180)
            if t.is_alive():
                return {"ok": False, "path": None, "error": "选择框未在超时内关闭"}
            if result["error"]:
                return {"ok": False, "path": None, "error": result["error"]}
            return {"ok": True, "path": result["path"]}
        finally:
            _pick_lock.release()

    # ------------------------------------------------------------------ 演示控制(仅 demo 模式)
    if demo:
        @app.post("/api/demo/phase")
        def api_demo_phase(body: DemoPhase):
            engine.lcu.set_phase(body.phase)  # FakeLCU 接口
            return {"ok": True, "phase": body.phase}

    return app
