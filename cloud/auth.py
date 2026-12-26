"""单用户会话与采集器分开鉴权。数据库仅保存随机凭据的摘要。"""

import hashlib
import secrets
import time
from collections import deque
from threading import Lock
from urllib.parse import urlsplit

from argon2.exceptions import VerifyMismatchError
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse

from .models import Login, Pair, Password
from .storage import HASHER, Store

LIFETIME = 7 * 86400


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def verifies(password, encoded):
    try:
        return HASHER.verify(encoded, password)
    except VerifyMismatchError:
        return False


class Limits:
    """单人实例对登录和配对分别限速，不信任请求提供的 IP。"""

    def __init__(self):
        self.lock = Lock()
        self.attempts = deque()

    def check(self):
        now = time.monotonic()
        with self.lock:
            while self.attempts and now - self.attempts[0] >= 60:
                self.attempts.popleft()
            if len(self.attempts) >= 12:
                raise HTTPException(429, "尝试过于频繁，请稍后重试")
            self.attempts.append(now)


def check_origin(origin):
    parsed = urlsplit(origin)
    if (
        not parsed.netloc
        or parsed.username
        or parsed.query
        or parsed.fragment
        or parsed.path
        or parsed.scheme not in {"https", "http"}
    ):
        raise ValueError("站点地址须为完整的 HTTPS 来源，不包含路径")
    local = parsed.hostname in {"127.0.0.1", "localhost", "::1"}
    if parsed.scheme != "https" and not local:
        raise ValueError("仅本机开发允许 HTTP")
    return local


class Auth:
    def __init__(self, store: Store, origin: str, demo: bool):
        self.local = check_origin(origin)
        if demo and not self.local:
            raise ValueError("演示版仅限本机使用")
        self.origin = origin
        self.secure = origin.startswith("https://")
        self.cookie = (
            "__Host-lol_session" if self.secure else f"lol_session_{urlsplit(origin).port or 80}"
        )
        self.store = store
        self.demo = demo

    def session_key(self, request):
        return digest(request.cookies.get(self.cookie, ""))

    def valid(self, key):
        with self.store.tx() as db:
            return bool(
                db.execute(
                    "SELECT 1 FROM sessions WHERE digest=? AND expires>?", (key, time.time())
                ).fetchone()
            )

    def require(self, request: Request):
        key = self.session_key(request)
        if not self.valid(key):
            raise HTTPException(401, "请先登录")
        return key

    def setup(self, app: FastAPI, notify):
        login_limit, pair_limit = Limits(), Limits()

        @app.middleware("http")
        async def guard(request: Request, call_next):
            host = request.headers.get("host", "")
            expected = urlsplit(self.origin).netloc
            origin = request.headers.get("origin")
            allowed = {expected}
            if self.local:
                # Vite 代理保留原 Host；开发只允许同机的前端端口。
                allowed.update({"127.0.0.1:5173", "localhost:5173"})
            if host not in allowed:
                return JSONResponse({"detail": "站点地址不匹配"}, 403)
            if origin and origin != f"{urlsplit(self.origin).scheme}://{host}":
                return JSONResponse({"detail": "拒绝跨站请求"}, 403)
            web_write = request.method not in {"GET", "HEAD"} and not request.url.path.startswith(
                "/api/collector/"
            )
            if web_write and (not origin or request.headers.get("sec-fetch-site") == "cross-site"):
                return JSONResponse({"detail": "操作须来自本站"}, 403)
            size = request.headers.get("content-length", "0")
            if (
                not size.isdecimal()
                or len(size) > 10
                or int(size) > 2097152
                or "transfer-encoding" in request.headers
            ):
                return JSONResponse({"detail": "请求体过大或无有效长度"}, 413)
            response = await call_next(request)
            response.headers["Cache-Control"] = "no-store"
            response.headers["X-Content-Type-Options"] = "nosniff"
            response.headers["Referrer-Policy"] = "no-referrer"
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
                "object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
            )
            return response

        @app.get("/api/session")
        def session(request: Request):
            logged_in = self.valid(self.session_key(request))
            with self.store.tx() as db:
                user = db.execute("SELECT username FROM owner").fetchone()[0] if logged_in else ""
            return {"authenticated": logged_in, "username": user, "demo": self.demo}

        @app.post("/api/login")
        def login(body: Login, response: Response):
            login_limit.check()
            token = secrets.token_urlsafe(32)
            with self.store.tx() as db:
                row = db.execute("SELECT * FROM owner").fetchone()
                if not verifies(body.password, row["password"]) or body.username != row["username"]:
                    raise HTTPException(401, "账号或密码有误")
                now = int(time.time())
                db.execute("DELETE FROM sessions WHERE expires<=?", (now,))
                db.execute("INSERT INTO sessions VALUES(?,?)", (digest(token), now + LIFETIME))
            response.set_cookie(
                self.cookie,
                token,
                httponly=True,
                secure=self.secure,
                samesite="strict",
                max_age=LIFETIME,
            )
            return {"authenticated": True, "username": row["username"], "demo": self.demo}

        @app.post("/api/logout")
        def logout(request: Request, response: Response):
            with self.store.tx() as db:
                db.execute("DELETE FROM sessions WHERE digest=?", (self.session_key(request),))
            response.delete_cookie(self.cookie, secure=self.secure, httponly=True, samesite="strict")
            return {"ok": True}

        @app.post("/api/password")
        def password(body: Password, request: Request):
            key = self.require(request)
            login_limit.check()
            with self.store.tx() as db:
                if not verifies(
                    body.old_password, db.execute("SELECT password FROM owner").fetchone()[0]
                ):
                    raise HTTPException(400, "当前密码有误")
                db.execute("UPDATE owner SET password=?", (HASHER.hash(body.new_password),))
                db.execute("DELETE FROM sessions WHERE digest<>?", (key,))
                db.execute("DELETE FROM pairing")
            return {"ok": True}

        @app.post("/api/devices/pair")
        def issue_code(request: Request):
            self.require(request)
            code = f"{secrets.randbelow(100000000):08d}"
            with self.store.tx() as db:
                db.execute("DELETE FROM pairing")
                db.execute("INSERT INTO pairing VALUES(?,?)", (digest(code), int(time.time()) + 600))
            return {"code": code, "expires_in": 600}

        @app.post("/api/collector/pair")
        def pair(body: Pair):
            pair_limit.check()
            with self.store.tx() as db:
                used = db.execute(
                    "DELETE FROM pairing WHERE digest=? AND expires>?",
                    (digest(body.code.strip()), time.time()),
                ).rowcount
                if not used:
                    raise HTTPException(401, "配对码已失效")
                token = secrets.token_urlsafe(32)
                device = db.execute(
                    "INSERT INTO devices(name,digest) VALUES(?,?)",
                    (body.name.strip() or "游戏电脑", digest(token)),
                ).lastrowid
            notify("settings")
            return {"device_id": device, "token": token}

        @app.delete("/api/devices/{device_id}")
        def revoke(device_id: int, request: Request):
            self.require(request)
            with self.store.tx() as db:
                if (
                    device_id <= 0
                    or not db.execute("DELETE FROM devices WHERE id=?", (device_id,)).rowcount
                ):
                    raise HTTPException(404, "找不到该设备")
            notify("settings", "state")
            return {"ok": True}
