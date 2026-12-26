"""Web 版 API。只向浏览器发送变更通知，重连时取当前快照，不回放旧对局。"""

import asyncio
import json
import logging
import threading
import time
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from lol_blacklist.blacklist import parse_bulk_ids

from .auth import Auth, digest
from .models import Bulk, Entry, Patch, Reasons, Sync, TagChange
from .storage import (
    MAX_GAMES,
    ONLINE_SECONDS,
    Store,
    active_device,
    add_entry,
    as_json,
    changed,
    current,
    entries,
    entry_data,
    games,
    iso,
    recheck,
    revision,
    selected_tags,
    sync,
    update_tag,
)

WEB_ROOT = Path(__file__).resolve().parents[1] / "frontend" / "dist"


def export_data(db):
    return {
        "version": 2,
        "blacklist": {"items": entries(db)},
        "history": {"games": games(db, raw=True)},
        "reasons": json.loads(db.execute("SELECT reasons FROM owner").fetchone()[0]),
    }


def create_app(store: Store, origin="http://127.0.0.1:8876", *, demo=False, web_root=WEB_ROOT):
    auth = Auth(store, origin, demo)
    signals = dict.fromkeys(("blacklist", "history", "settings", "state"), 0)
    lock = threading.Lock()

    def notify(*topics):
        with lock:
            for topic in topics:
                signals[topic] += 1

    async def maintenance():
        while True:
            try:
                await asyncio.to_thread(store.backup)
            except Exception:
                logging.getLogger(__name__).exception("自动备份失败")
            await asyncio.sleep(3600)

    @asynccontextmanager
    async def lifespan(_):
        job = None if demo else asyncio.create_task(maintenance())
        yield
        if job:
            job.cancel()
            with suppress(asyncio.CancelledError):
                await job

    app = FastAPI(title="LOL 黑名单助手", openapi_url=None, lifespan=lifespan)
    auth.setup(app, notify)
    private = APIRouter(dependencies=[Depends(auth.require)])

    @app.exception_handler(RequestValidationError)
    async def invalid_request(_request, _err):
        # FastAPI 默认验证错误含原始 input，不能回显密码或凭据。
        return JSONResponse({"detail": "请求格式有误，请检查必填字段、长度和 ID"}, 422)

    @app.get("/health")
    def health():
        return {"ok": True}

    @private.get("/api/state")
    def state():
        with store.tx() as db:
            return current(db, demo)

    @private.get("/api/settings")
    def settings():
        with store.tx() as db:
            devices = [
                {
                    "id": d["id"],
                    "name": d["name"],
                    "last_seen_at": iso(d["seen"]) if d["seen"] else None,
                    "online": bool(d["seen"] and d["seen"] > time.time() - ONLINE_SECONDS),
                }
                for d in db.execute("SELECT * FROM devices WHERE id>0 ORDER BY id DESC")
            ]
            reasons = json.loads(db.execute("SELECT reasons FROM owner").fetchone()[0])
        return {"devices": devices, "reasons": reasons}

    @private.put("/api/settings")
    def update_settings(body: Reasons):
        reasons = list(dict.fromkeys(s.strip() for s in body.reasons if s.strip()))
        with store.tx() as db:
            db.execute("UPDATE owner SET reasons=?", (as_json(reasons),))
        notify("settings")
        return {"ok": True, "reasons": reasons}

    @private.patch("/api/settings/tags")
    def edit_tag(body: TagChange):
        try:
            with store.tx() as db:
                reasons = update_tag(db, body.original, body.name)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        notify("settings")
        if body.original and body.name:
            notify("blacklist")
        return {"reasons": reasons}

    @private.get("/api/export")
    def export():
        with store.tx() as db:
            data = export_data(db)
        return JSONResponse(
            data, headers={"Content-Disposition": 'attachment; filename="lol-blacklist.json"'}
        )

    @private.get("/api/history")
    def history(q: str = Query("", max_length=256), limit: int = Query(MAX_GAMES, ge=1, le=MAX_GAMES)):
        with store.tx() as db:
            return {
                "games": games(db, q.strip(), limit),
                "count": db.execute("SELECT count(*) FROM history").fetchone()[0],
                "max": MAX_GAMES,
            }

    @private.get("/api/blacklist")
    def blacklist(q: str = Query("", max_length=256)):
        query = q.strip().casefold()
        with store.tx() as db:
            rows = entries(db)
        return [
            r
            for r in rows
            if not query
            or any(query in t.casefold() for t in r["tags"])
            or any(
                query in str(r[k] or "").casefold()
                for k in ("display_name", "tagline", "notes", "puuid", "summoner_id")
            )
        ]

    @private.post("/api/blacklist")
    def add(body: Entry):
        try:
            with store.tx() as db:
                row, _ = add_entry(db, body.model_dump())
                recheck(db)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        notify("blacklist")
        return row

    @private.post("/api/blacklist/bulk")
    def bulk(body: Bulk):
        try:
            items = parse_bulk_ids(body.text, limit=501)
        except ValueError as exc:
            raise HTTPException(400, "数字 ID 过长") from exc
        if not 1 <= len(items) <= 500:
            raise HTTPException(400, "一次请输入 1 至 500 个有效 ID")
        result = {"added": [], "updated": [], "failed": []}
        with store.tx() as db:
            for item in items:
                raw = item.pop("raw")
                try:
                    entry = Entry(**item, notes=body.notes, tags=body.tags)
                    row, existed = add_entry(db, entry.model_dump())
                    result["updated" if existed else "added"].append(row)
                except ValueError:
                    result["failed"].append({"raw": raw, "error": "玩家 ID 或备注格式有误"})
            recheck(db)
        notify("blacklist")
        counts = {k: len(v) for k, v in result.items()}
        return {
            **result,
            "counts": {"parsed": len(items), **counts},
            "rows": result["added"] + result["updated"],
        }

    @private.patch("/api/blacklist/{key}")
    def edit(key: int, body: Patch):
        with store.tx() as db:
            old = db.execute("SELECT * FROM blacklist WHERE id=?", (key,)).fetchone()
            if old is None:
                raise HTTPException(404, "该条目已移除")
            row = entry_data(old)
            if body.tags is not None:
                try:
                    row["tags"] = selected_tags(db, body.tags, row["tags"])
                except ValueError as exc:
                    raise HTTPException(409, str(exc)) from exc
            if body.notes is not None:
                row["notes"] = body.notes.strip()
            db.execute(
                "UPDATE blacklist SET notes=?, tags=? WHERE id=?",
                (row["notes"], as_json(row["tags"]), key),
            )
            changed(db)
        notify("blacklist")
        return row

    @private.delete("/api/blacklist/{key}")
    def delete(key: int):
        with store.tx() as db:
            if not db.execute("DELETE FROM blacklist WHERE id=?", (key,)).rowcount:
                raise HTTPException(404, "该条目已移除")
            changed(db)
        notify("blacklist")
        return {"ok": True}

    @app.post("/api/collector/sync")
    def ingest(request: Request, body: Sync):
        bearer = request.headers.get("authorization", "")
        if not bearer.startswith("Bearer "):
            raise HTTPException(401, "缺少设备凭据")
        try:
            with store.tx() as db:
                row = db.execute(
                    "SELECT id FROM devices WHERE digest=?", (digest(bearer[7:]),)
                ).fetchone()
                if not row:
                    raise HTTPException(401, "设备已撤销")
                if demo:
                    db.execute("UPDATE devices SET seen=NULL WHERE id=0")
                before = revision(db)
                altered = sync(db, row["id"], body)
                version = revision(db)
                rows = entries(db) if version != body.revision else None
        except ValueError as exc:
            raise HTTPException(400, "对局信息冲突") from exc
        if before != version:
            notify("blacklist")
        if body.games:
            notify("history")
        if altered:
            notify("state", "settings")
        return {"ok": True, "revision": version, "blacklist": rows}

    if demo:
        from .demo import scenario, seed

        with store.tx() as db:
            seed(db)

        @private.post("/api/demo/phase")
        def switch(body: dict[str, str]):
            try:
                with store.tx() as db:
                    scenario(db, body.get("phase"))
            except ValueError as exc:
                raise HTTPException(400, "未知演示场景") from exc
            notify("state", "blacklist", "history")
            return {"ok": True}

    def active_id():
        with store.tx() as db:
            row = active_device(db)
            return row["id"] if row else None

    @private.get("/events")
    async def events(request: Request):
        key = auth.session_key(request)

        async def stream():
            last = signals.copy()
            active = await asyncio.to_thread(active_id)
            tick = 0
            yield ": connected\n\n"
            while True:
                await asyncio.sleep(0.5)
                tick += 1
                updates = signals.copy()
                # 采集进程异常退出时没有离线消息，需要服务器按最后心跳撤销实时视图。
                if tick % 6 == 0 or last != updates:
                    if not await asyncio.to_thread(auth.valid, key):
                        return
                    new_id = await asyncio.to_thread(active_id)
                    if new_id != active:
                        active = new_id
                        yield 'data: {"type":"state"}\n\ndata: {"type":"settings"}\n\n'
                for topic, value in updates.items():
                    if value != last[topic]:
                        yield "data: " + as_json({"type": topic}) + "\n\n"
                last = updates
                if tick % 30 == 0:
                    yield ": heartbeat\n\n"

        return StreamingResponse(
            stream(), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"}
        )

    app.include_router(private)
    if web_root and (web_root / "index.html").is_file():
        app.mount("/", StaticFiles(directory=web_root, html=True))
    return app
