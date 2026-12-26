"""LCU 轮询与云端同步分开运行，云端慢或断线时仍能用最近的名单提醒。"""

from __future__ import annotations

import logging
import sqlite3
import threading
import uuid
from pathlib import Path

import requests

from lol_blacklist.events import EOG_TRIGGER_PHASES, BlacklistEngine
from lol_blacklist.lcu import BaseLCU

from .storage import Cache, Outbox
from .transport import Cloud

logger = logging.getLogger(__name__)


class LocalEngine(BlacklistEngine):
    """不写旧助手的日志和数据目录。"""

    def _log(self, msg: str) -> None:
        logger.debug("%s", msg)

    def _log_lcu_error(self, exc: Exception) -> None:
        logger.debug("游戏客户端不可用，等待下次轮询")


class Monitor:
    def __init__(self, root: Path, lcu: BaseLCU, cloud: Cloud, notify=print):
        self.cloud, self.notify = cloud, notify
        self.changed = threading.Event()
        self.stopping = threading.Event()
        self.cache = Cache(root / "cache.json")
        self.outbox = Outbox(root / "pending.sqlite3", self.changed)
        self.engine = LocalEngine(lcu, self.cache, self)
        self.engine.history = self.outbox
        self.revision = -1
        self.status = "准备同步"
        self._lock = threading.Lock()
        self._phase = None
        self._has_result = False
        self._key = ""
        self._team: list[dict] = []
        self._notified: set[int] = set()

    def set_status(self, text: str) -> None:
        if not self.engine.connected:
            self.on_phase(None)
        self.changed.set()

    def on_phase(self, phase: str | None) -> None:
        with self._lock:
            if self._phase not in EOG_TRIGGER_PHASES:
                self._has_result = False
            self._phase = phase
            if phase == "ChampSelect":
                # 无 gameId 时只在真正进入选人阶段生成一次，重查不能重复计数。
                self._key, self._team = uuid.uuid4().hex, []
                self._notified.clear()
            elif phase not in EOG_TRIGGER_PHASES | {"InProgress", "GameStart", "Reconnect"}:
                self._key, self._team = "", []
        self.changed.set()

    def on_team_snapshot(self, game_id, players: list[dict]) -> None:
        with self._lock:
            if self._phase != "ChampSelect":
                return
            if game_id:
                self._key = str(game_id)
            self._team = [
                {k: p.get(k) for k in ("name", "puuid", "summoner_id", "position")}
                for p in players
                if not p.get("is_me")
            ]
        self.changed.set()

    def on_champ_check(self, *, hits: list[dict], **kwargs) -> None:
        with self._lock:
            if self._phase != "ChampSelect":
                return
            key = self._key
            fresh = [h for h in hits if h["id"] not in self._notified]
            self._notified.update(h["id"] for h in fresh)
        if fresh:
            names = "、".join(h.get("display_name") or "未知玩家" for h in fresh)
            self.notify("命中黑名单", names)
            try:
                self.outbox.record_hits(key, [h["id"] for h in fresh])
            except sqlite3.Error:
                self.notify("本机缓存写入失败", "离线命中无法补传，请确认磁盘可写。")

    def on_eog_status(self, *, state: str, message: str) -> None:
        if state == "fetching":
            with self._lock:
                if not self._key:
                    self._key = uuid.uuid4().hex
                self.outbox.local_id = self._key

    def show_eog(self, players, **kwargs) -> None:
        with self._lock:
            self._has_result = True
        self.changed.set()

    def state(self) -> dict:
        with self._lock:
            phase = self._phase
            if phase in EOG_TRIGGER_PHASES:
                phase = "EndOfGame" if self._has_result else "WaitingForStats"
            return {
                "connected": self.engine.connected,
                "phase": phase,
                "me": self.engine.me_name if self.engine.connected else "",
                "match_key": self._key,
                "teammates": self._team,
            }

    def sync(self) -> None:
        state = self.state()
        # 先取状态再读取队列，避免响应刚到时发送「已结算」却漏掉本局名单。
        batch = self.outbox.batch()
        hits = self.outbox.hit_batch()
        reply = self.cloud.sync(
            {
                **state,
                "games": [game for _, game in batch],
                "pending_hits": hits,
                "revision": self.revision,
            }
        )
        self.outbox.acknowledge(batch, hits)
        if reply["blacklist"] is not None:
            self.cache.replace(reply["blacklist"])
            self.revision = reply["revision"]
            # 使用已解析的名单重查，不为云端备注变更额外访问游戏客户端。
            snapshot = self.state()
            if snapshot["phase"] == "ChampSelect":
                hits = [
                    self.cache.find_by_identity(p["puuid"], p["summoner_id"], p["name"])
                    for p in snapshot["teammates"]
                ]
                self.on_champ_check(hits=[h for h in hits if h])
        self.status = "已同步" if state["connected"] else "已同步，等待游戏客户端"

    def stop(self) -> None:
        self.stopping.set()
        self.changed.set()
        self.engine.stop()

    def run(self) -> None:
        self.engine.start()
        delay = 2
        try:
            while not self.stopping.is_set():
                self.changed.clear()
                try:
                    self.sync()
                except (requests.RequestException, ValueError, OSError, sqlite3.Error):
                    if delay == 2:
                        self.notify("同步失败", "继续使用本机缓存，恢复连接后自动补传。")
                    self.status = "同步失败，正在重试"
                    self.stopping.wait(delay)
                    delay = min(30, delay * 2)
                else:
                    delay = 2
                    self.changed.wait(4)
        finally:
            self.stop()
