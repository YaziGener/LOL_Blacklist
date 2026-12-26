"""只读名单缓存与待传对局。采集端不改服务器的命中计数，也不保存已发送的完整战绩。"""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from contextlib import closing
from datetime import datetime
from pathlib import Path

from lol_blacklist.blacklist import Blacklist
from lol_blacklist.identity_match import match

from .transport import atomic_write


class Cache(Blacklist):
    def find_by_identity(self, puuid=None, summoner_id=None, display_name=None):
        return match(self.all(), {"puuid": puuid, "summoner_id": summoner_id, "name": display_name})

    def register_hit(self, entry_id: int) -> None:
        # 计数由服务端按 match_key 去重。离线缓存仅用于本机提醒。
        pass

    def replace(self, rows: list[dict]) -> None:
        if not all(isinstance(r, dict) and type(r.get("id")) is int for r in rows):
            raise ValueError("服务器名单格式错误，保留原缓存。")
        payload = {"items": rows, "next_id": max((r["id"] for r in rows), default=0) + 1}
        atomic_write(self.path, json.dumps(payload, ensure_ascii=False).encode())
        self.switch_to(self.path)


PLAYER_FIELDS = ("name", "puuid", "summoner_id", "champion", "kda", "is_me", "is_me_team")


class Outbox:
    """复用引擎的 history.add_game 和 history.games 协议，结算与补录都进入同一队列。"""

    def __init__(self, path: Path, changed: threading.Event):
        self.path, self.changed = path, changed
        self.local_id = uuid.uuid4().hex
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS games (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                game_id UNIQUE, local_id TEXT UNIQUE NOT NULL, payload TEXT
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS hits (
                match_key TEXT NOT NULL, entry_id INTEGER NOT NULL, ts TEXT NOT NULL,
                PRIMARY KEY (match_key, entry_id)
            )""")

    def games(self) -> list[dict]:
        with closing(sqlite3.connect(self.path)) as db:
            return [
                {"game_id": row[0]}
                for row in db.execute("SELECT game_id FROM games WHERE game_id IS NOT NULL")
            ]

    def add_game(self, *, game_id, mode, my_win, players, source, ts=None) -> None:
        # 战绩接口有时尚未刷新，返回的是上一局。它的 ID 不能占用本局快照的临时标识。
        local_id = f"history-{game_id}" if source in {"backfill", "history"} else self.local_id
        game = {
            "game_id": game_id or None,
            "local_id": local_id,
            "mode": mode,
            "my_win": my_win,
            "source": source,
            "ts": ts or datetime.now().astimezone().isoformat(timespec="seconds"),
            "players": [{k: p.get(k) for k in PLAYER_FIELDS} for p in players],
        }
        with closing(sqlite3.connect(self.path)) as db, db:
            # 同一局可能先收到 5 人快照，稍后才拿到完整 10 人结算。
            # 替换时分配新 seq，旧请求的确认不能删掉刚写入的补全版本。
            command = "IGNORE" if source == "backfill" else "REPLACE"
            db.execute(
                f"INSERT OR {command} INTO games(game_id,local_id,payload) VALUES (?,?,?)",
                (game["game_id"], local_id, json.dumps(game, ensure_ascii=False)),
            )
        self.changed.set()

    def batch(self) -> list[tuple[int, dict]]:
        with closing(sqlite3.connect(self.path)) as db:
            return [
                (seq, json.loads(payload))
                for seq, payload in db.execute(
                    "SELECT seq,payload FROM games WHERE payload IS NOT NULL ORDER BY seq LIMIT 30"
                )
            ]

    def record_hits(self, key: str, ids: list[int]) -> None:
        # 断网可能持续整个选人阶段。只补传命中标识，不重放已经过期的实时状态。
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executemany("INSERT OR IGNORE INTO hits VALUES(?,?,?)", [(key, i, now) for i in ids])
        self.changed.set()

    def hit_batch(self) -> list[dict]:
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            return [dict(row) for row in db.execute("SELECT * FROM hits ORDER BY rowid LIMIT 100")]

    def acknowledge(self, batch: list[tuple[int, dict]], hits=()) -> None:
        if not batch and not hits:
            return
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executemany("DELETE FROM hits WHERE match_key=:match_key AND entry_id=:entry_id", hits)
            db.executemany("UPDATE games SET payload=NULL WHERE seq=?", [(seq,) for seq, _ in batch])
            # 只保留最近已发送的 ID 供启动补录判重，待发送的局永不按数量裁剪。
            db.execute("""DELETE FROM games WHERE seq IN (
                SELECT seq FROM games WHERE payload IS NULL ORDER BY seq DESC LIMIT -1 OFFSET 200
            )""")
        if len(batch) == 30 or len(hits) == 100:
            self.changed.set()
