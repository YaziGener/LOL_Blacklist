"""Web 版 UI 适配层。

与旧 tkinter App 实现**同一套回调协议**(set_status / show_hit / show_eog / notify),
因此 events.py 的状态机无需改动 —— 只把通知/提醒/结算事件转成结构化 JSON 推给
SSE 广播中心, 由浏览器控制台渲染。

另起一个采样线程每秒读引擎的 phase/connected, 变化时推送结构化 state 事件,
并用 15s 心跳保活 SSE 连接。
"""
from __future__ import annotations

import threading
import time
from typing import Optional

from .broadcast import Broadcaster

HEARTBEAT_SECONDS = 15.0


class WebUI:
    """引擎回调的 Web 适配器。所有方法都可从引擎线程直接调用(内部线程安全)。"""

    def __init__(self, broadcaster: Broadcaster, engine=None, *, demo: bool = False):
        self.broadcaster = broadcaster
        self.engine = engine
        self.demo = demo
        self._status_text = "启动中..."
        self._last_state: dict | None = None
        self._last_heartbeat = 0.0
        self._stop = threading.Event()
        self._sampler: Optional[threading.Thread] = None

    # ------------------------------------------------------------- 引擎回调协议
    def set_status(self, text: str) -> None:
        self._status_text = text

    def notify(self, title: str, msg: str) -> None:
        self.broadcaster.push({"type": "toast", "title": title, "message": msg})

    def show_hit(self, rows: list[dict], me_name: str = "我") -> None:
        self.broadcaster.push({
            "type": "hit",
            "rows": rows,
            "me": me_name,
            "ts": time.time(),
        })

    def on_eog_status(self, *, state: str, message: str = "") -> None:
        """结算数据获取状态: fetching(抓取中) / fallback(已降级) / failed(失败)。"""
        self.broadcaster.push({
            "type": "eog-status",
            "state": state,
            "message": message,
            "ts": time.time(),
        })

    def on_champ_checking(self, *, me_name: str, step: str) -> None:
        """选人检查过程中的进度(读取名单/等待/核对), 让前端有"加载中"反馈。"""
        self.broadcaster.push({
            "type": "checking",
            "me": me_name,
            "step": step,
            "ts": time.time(),
        })

    def on_champ_check(self, *, me_name: str, hits: list[dict],
                       checked: int, total: int, teammates: Optional[list[dict]] = None) -> None:
        """每次进选人阶段的检测结论(无论命中与否都推送, 前端给红/绿反馈)。"""
        self.broadcaster.push({
            "type": "check",
            "me": me_name,
            "hits": hits,
            "checked": checked,
            "total": total,
            "teammates": teammates or [],
            "ts": time.time(),
        })

    def show_eog(self, players: list[dict], game_id=None, my_win: Optional[bool] = None) -> None:
        self.broadcaster.push({
            "type": "eog",
            "players": players,
            "game_id": game_id,
            "my_win": my_win,
            "ts": time.time(),
        })

    # ------------------------------------------------------------- 采样器(推送 state + 心跳)
    def start_sampler(self) -> None:
        self._sampler = threading.Thread(target=self._sampler_loop, name="webui-sampler", daemon=True)
        self._sampler.start()

    def stop(self) -> None:
        self._stop.set()

    def _sampler_loop(self) -> None:
        while not self._stop.is_set():
            try:
                self._tick()
            except Exception:
                pass
            time.sleep(1.0)

    def _tick(self) -> None:
        engine = self.engine
        now = time.time()
        state = {
            "type": "state",
            "connected": bool(engine.connected) if engine else True,
            "phase": engine.phase if engine else None,
            "me": engine.me_name if engine else "我",
            "status": self._status_text,
            "demo": self.demo,
            "ts": now,
        }
        # 变化比较排除时间戳(否则每秒都视为变化)
        sig = {k: v for k, v in state.items() if k != "ts"}
        changed = sig != self._last_state
        heartbeat = (now - self._last_heartbeat) >= HEARTBEAT_SECONDS
        if changed or heartbeat:
            self._last_state = sig
            self._last_heartbeat = now
            self.broadcaster.push(state)
