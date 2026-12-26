"""本地对局历史留存(JSON)。

为什么自己做: 国服 `/lol-match-history/.../{gameId}` 单局明细实测 404(列表可用但拿不到名单),
所以"浏览历史对局并拉黑"只能靠程序自己在结算时把名单存下来。

设计:
- 文件 `<数据目录>/history.json`, 结构 {"next_no": int, "games": [局...]};
- 每局: {no, ts, game_id, mode, my_win, source, players:[{name,champion,kda,kills,deaths,
  assists,puuid,summoner_id,is_me,is_me_team}]};
- 同一 game_id 重复写入视为"补齐"(更新该局, 不新增条目);
- 只保留最近 max_games 局, 超出丢弃最旧;
- 线程锁 + 原子写 + 损坏转 .bad 容错, 与黑名单存储策略一致。
"""
from __future__ import annotations

import json
import os
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

_LOCK = threading.RLock()
DEFAULT_MAX_GAMES = 200


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _key_of(player: dict) -> str:
    """玩家身份键(用于"历史相遇次数"统计): puuid > summoner_id > 名字。"""
    if player.get("puuid"):
        return f"p:{player['puuid']}"
    if player.get("summoner_id"):
        return f"s:{player['summoner_id']}"
    return f"n:{str(player.get('name') or '?').casefold()}"


class History:
    def __init__(self, path: str | Path, max_games: int = DEFAULT_MAX_GAMES):
        self.path = Path(path)
        self.max_games = max(1, int(max_games))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._data = self._load()

    # ------------------------------------------------------------------ 底层
    def switch_to(self, path: str | Path) -> int:
        """运行时切换历史文件并重新加载(不复制数据), 返回局数。

        与黑名单一样: 就地改 self.path/self._data, 因为引擎持有同一实例。
        """
        with _LOCK:
            self.path = Path(path)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._data = self._load()
            return len(self._data.get("games") or [])

    def _load(self) -> dict:
        if self.path.exists():
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(data, dict) and isinstance(data.get("games"), list):
                    data.setdefault("next_no", 1)
                    return data
                raise ValueError("结构不正确")
            except Exception:
                bad = Path(str(self.path) + ".bad")
                try:
                    if not bad.exists():
                        os.replace(self.path, bad)
                    print(f"[警告] 对局历史文件损坏, 已备份为 {bad.name}, 以空历史启动")
                except OSError:
                    pass
        return {"next_no": 1, "games": []}

    def _write(self) -> None:
        tmp = Path(str(self.path) + ".tmp")
        try:
            tmp.write_text(json.dumps(self._data, ensure_ascii=False, indent=2),
                           encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError as exc:
            print(f"[错误] 对局历史写入失败({exc}); 若为磁盘掉线, 请检查磁盘")

    # ------------------------------------------------------------------ 写
    def add_game(self, game_id=None, mode=None, my_win=None,
                 players: Optional[list[dict]] = None, source: str = "eog",
                 ts: Optional[str] = None) -> Optional[dict]:
        """保存/更新一局。players 为空则忽略。

        ts: 对局开始时间(ISO)。补录时要用对局真实时间, 不能记成"现在"。
        """
        players = [p for p in (players or []) if isinstance(p, dict)]
        if not players:
            return None
        slim = []
        for p in players:
            slim.append({
                "name": p.get("name") or "?",
                "champion": p.get("champion") or "-",
                "kda": p.get("kda") or "-",
                "puuid": p.get("puuid"),
                "summoner_id": p.get("summoner_id"),
                "is_me": bool(p.get("is_me")),
                "is_me_team": bool(p.get("is_me_team")),
            })
        with _LOCK:
            existing = None
            if game_id:
                for g in self._data["games"]:
                    if g.get("game_id") == game_id:
                        existing = g
                        break
            if existing is not None:
                existing.update({"players": slim, "mode": mode or existing.get("mode"),
                                 "my_win": my_win if my_win is not None else existing.get("my_win"),
                                 "source": source,
                                 "ts": existing.get("ts") or ts or _now()})
                self._write()
                return dict(existing)
            game = {
                "no": int(self._data.get("next_no") or 1),
                "ts": ts or _now(),
                "game_id": game_id,
                "mode": mode,
                "my_win": my_win,
                "source": source,
                "players": slim,
            }
            self._data["next_no"] = game["no"] + 1
            self._data["games"].append(game)
            # 裁剪: 只保留最近 max_games 局
            if len(self._data["games"]) > self.max_games:
                self._data["games"] = self._data["games"][-self.max_games:]
            self._write()
            return dict(game)

    def delete(self, no: int) -> bool:
        with _LOCK:
            before = len(self._data["games"])
            self._data["games"] = [g for g in self._data["games"] if g.get("no") != no]
            if len(self._data["games"]) != before:
                self._write()
                return True
            return False

    def clear(self) -> int:
        with _LOCK:
            n = len(self._data["games"])
            self._data = {"next_no": int(self._data.get("next_no") or 1), "games": []}
            self._write()
            return n

    # ------------------------------------------------------------------ 读
    def _meet_counts(self) -> dict[str, int]:
        """每个身份键出现的局数(用于"历史相遇 N 次")。"""
        counts: dict[str, int] = {}
        for g in self._data["games"]:
            seen = set()
            for p in g.get("players") or []:
                k = _key_of(p)
                if k in seen:
                    continue
                seen.add(k)
                counts[k] = counts.get(k, 0) + 1
        return counts

    def games(self, limit: Optional[int] = None, keyword: Optional[str] = None) -> list[dict]:
        """按时间倒序返回对局; 每个玩家带 meet(历史相遇局数)。
        keyword 命中任一玩家名字则保留该局。"""
        with _LOCK:
            meets = self._meet_counts()
            # 按对局时间倒序 —— 不能只按 no 排: 补录是按"列表顺序"插入的,
            # no 的顺序不等于时间顺序(否则补进来的旧局会排到最新一局前面)。
            games = sorted(self._data["games"],
                           key=lambda g: (str(g.get("ts") or ""), int(g.get("no") or 0)),
                           reverse=True)
            out: list[dict] = []
            for g in games:
                players = []
                hit_kw = False
                for p in g.get("players") or []:
                    q = dict(p)
                    q["meet"] = meets.get(_key_of(p), 1)
                    if keyword and keyword.casefold() in str(p.get("name") or "").casefold():
                        hit_kw = True
                    players.append(q)
                if keyword and not hit_kw:
                    continue
                item = dict(g)
                item["players"] = players
                out.append(item)
            if limit:
                out = out[: max(1, int(limit))]
            return out

    def count(self) -> int:
        with _LOCK:
            return len(self._data["games"])

    def stats(self) -> dict[str, Any]:
        with _LOCK:
            return {"count": len(self._data["games"]), "max": self.max_games,
                    "path": str(self.path)}
