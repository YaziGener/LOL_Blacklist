"""轻量 SSE(Server-Sent Events)广播中心。

- 引擎/WebUI 在普通线程里调用 push(event) —— 通过 call_soon_threadsafe 投递到
  uvicorn 事件循环, 再分发到每个订阅连接(浏览器页面);
- 保存最近 N 条事件, 新连接先回放(补上订阅前的命中/结算);
- 纯本地 127.0.0.1 使用, 无鉴权需求。
"""
from __future__ import annotations

import asyncio
from collections import deque
from typing import Any, AsyncIterator


class Broadcaster:
    def __init__(self, max_history: int = 200):
        self._history: deque[dict] = deque(maxlen=max_history)
        self._clients: set[asyncio.Queue] = set()
        self._loop: asyncio.AbstractEventLoop | None = None

    # ------------------------------------------------------------- 生命周期
    async def start(self) -> None:
        """在 uvicorn 事件循环内调用一次(通过 lifespan)。"""
        self._loop = asyncio.get_running_loop()

    # ------------------------------------------------------------- 线程安全推送
    def push(self, event: dict[str, Any]) -> None:
        if not isinstance(event, dict):
            return
        event.setdefault("ts", None)
        self._history.append(event)
        loop = self._loop
        if loop is None or loop.is_closed():
            return  # 服务未就绪: 事件已入历史, 新连接会回放
        try:
            loop.call_soon_threadsafe(self._fanout, event)
        except RuntimeError:
            pass

    def _fanout(self, event: dict[str, Any]) -> None:  # loop 线程内执行
        for q in list(self._clients):
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:
                pass

    def recent(self, limit: int = 50) -> list[dict[str, Any]]:
        """最近事件(新连接回放 / 调试用)。"""
        return list(self._history)[-limit:]

    # ------------------------------------------------------------- 订阅(供 SSE 路由)
    async def subscribe(self) -> AsyncIterator[dict[str, Any]]:
        q: asyncio.Queue = asyncio.Queue(maxsize=500)
        self._clients.add(q)
        try:
            for ev in list(self._history):  # 先回放历史
                yield ev
            while True:
                ev = await q.get()
                yield ev
        finally:
            self._clients.discard(q)
