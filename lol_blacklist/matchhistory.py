"""客户端本地对局历史的读取 —— 修正路径 + 统一解析 + "补录"。

## 为什么单独一个模块

国服有两个长得很像但只有一个能用的接口, 之前两处代码都用错了那条, 而且都被
`except Exception` 静默吞掉, 所以"看起来有兜底、其实没生效":

    ✅ /lol-match-history/v1/games/{gameId}                            完整 10 人名单
    ❌ /lol-match-history/v1/products/lol/{puuid}/matches/{gameId}     实测 404

（2026-09-19 实机验证）

## 列表与明细的差别（实测）

- **列表** `/lol-match-history/v1/products/lol/{puuid}/matches`
  → `{"platformId","accountId","games":{"gameCount":N,"games":[...]}}`
  每局含 `gameId / gameCreation / gameMode / mapId / queueId / teams` ——
  **但 `participants` 只含你自己那一个**，拿不到对手。
- **明细** `/lol-match-history/v1/games/{gameId}` → 完整 10 个 `participants`
  与 `participantIdentities`。

## 字段陷阱（实测）

- `teams[].win` 是字符串 `"Win"` / `"Fail"`，且 `isWinningTeam` 为 None
  → 判胜负优先用自己 participant 的 `stats.win`（真布尔），别直接拿字符串当布尔用。
- 客户端本地缓存很浅（实测只有最近 6 局），所以"补录"能回溯的范围就是这个窗口。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Callable, Optional

LIST_PATH = "/lol-match-history/v1/products/lol/{puuid}/matches"
DETAIL_PATH = "/lol-match-history/v1/games/{game_id}"
DEFAULT_TIMEOUT = 6.0


def _u(stats: dict, *keys) -> int:
    """大小写都试一遍取整数(国服不同接口键名大小写不一致)。"""
    for k in keys:
        v = stats.get(k)
        if v is None:
            continue
        try:
            return int(v)
        except (TypeError, ValueError):
            continue
    return 0


def list_recent(lcu, puuid: str, count: int = 20,
                timeout: float = DEFAULT_TIMEOUT) -> list[dict]:
    """取最近的局列表。任何失败都返回 []（调用方自行决定降级）。"""
    if not puuid:
        return []
    try:
        data = lcu.get(LIST_PATH.format(puuid=puuid),
                       params={"begIndex": 0, "endIndex": max(1, int(count))},
                       timeout=timeout)
    except Exception:
        return []
    if not isinstance(data, dict):
        return []
    games = (data.get("games") or {}).get("games") if isinstance(data.get("games"), dict) else data.get("games")
    if not isinstance(games, list):
        return []
    return [g for g in games if isinstance(g, dict) and g.get("gameId")]


def latest_game_id(lcu, puuid: str, timeout: float = DEFAULT_TIMEOUT) -> Optional[int]:
    items = list_recent(lcu, puuid, count=1, timeout=timeout)
    return items[0].get("gameId") if items else None


def get_detail(lcu, game_id, timeout: float = DEFAULT_TIMEOUT) -> Optional[dict]:
    """取单局明细（完整 10 人）。失败返回 None。

    注意路径: 是 `/v1/games/{id}`, **不是** `/products/lol/{puuid}/matches/{id}`（后者 404）。
    """
    if not game_id:
        return None
    try:
        data = lcu.get(DETAIL_PATH.format(game_id=game_id), timeout=timeout)
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def game_time(detail: dict) -> Optional[str]:
    """对局开始时间 → 本地 ISO 字符串(给 History 的 ts 用, 别用"现在")。"""
    ms = detail.get("gameCreation")
    if ms:
        try:
            return datetime.fromtimestamp(int(ms) / 1000).isoformat(timespec="seconds")
        except (TypeError, ValueError, OSError):
            pass
    raw = detail.get("gameCreationDate")
    if isinstance(raw, str) and raw:
        try:
            return datetime.fromisoformat(raw.replace("Z", "+00:00")).astimezone().isoformat(timespec="seconds")
        except ValueError:
            return None
    return None


def game_mode(detail: dict) -> Optional[str]:
    return detail.get("gameMode") or detail.get("gameType")


def parse_players(detail: dict, *,
                  lookup: Optional[Callable] = None,
                  is_me: Optional[Callable] = None,
                  champion_name: Optional[Callable] = None,
                  blacklist_lookup: Optional[Callable] = None
                  ) -> tuple[list[dict], Optional[bool]]:
    """把单局明细解析成内部 players 结构, 返回 (players, my_win)。

    my_win 一定是 bool 或 None —— 绝不要把 "Win"/"Fail" 字符串当布尔带出去
    （字符串 "Fail" 也是真值, UI 会显示成"胜"）。
    """
    from .resolver import identity_from

    info = {it.get("participantId"): (it.get("player") if isinstance(it.get("player"), dict) else {})
            for it in (detail.get("participantIdentities") or []) if isinstance(it, dict)}
    players: list[dict] = []
    my_team_id = None
    my_win: Optional[bool] = None

    for part in detail.get("participants") or []:
        if not isinstance(part, dict):
            continue
        pl = dict(info.get(part.get("participantId")) or {})
        for k in ("championId", "teamId", "stats"):
            if k in part:
                pl[k] = part[k]
        ident = lookup(identity_from(pl)) if lookup else identity_from(pl)
        if not (ident.name or ident.has_id):
            continue
        tid = pl.get("teamId")
        stats = pl.get("stats") if isinstance(pl.get("stats"), dict) else {}
        me = bool(is_me(ident)) if is_me else False
        if me:
            my_team_id = tid
            win_flag = stats.get("win")
            if isinstance(win_flag, bool):
                my_win = win_flag
        champ = None
        if champion_name:
            champ = champion_name(pl.get("championId"))
        row = {
            "name": ident.name or "?",
            "champion": champ or "-",
            "kda": f"{_u(stats,'CHAMPIONS_KILLED','kills')} / "
                   f"{_u(stats,'NUM_DEATHS','deaths')} / {_u(stats,'ASSISTS','assists')}",
            "team_id": tid,
            "is_me": me,
            "is_me_team": False,
            "puuid": ident.puuid,
            "summoner_id": ident.summoner_id,
            "blacklisted": False,
            "blacklist_id": None,
            "notes": "",
        }
        players.append(row)

    if not players:
        return [], None

    for p in players:
        p["is_me_team"] = (my_team_id is not None and p["team_id"] == my_team_id)

    # my_win 兜底: 自己的 stats.win 没拿到时, 用 teams[].win 字符串判断
    if my_win is None and my_team_id is not None:
        for t in (detail.get("teams") or []):
            if isinstance(t, dict) and t.get("teamId") == my_team_id:
                w = t.get("win")
                if isinstance(w, bool):
                    my_win = w
                elif isinstance(w, str) and w:
                    my_win = (w.strip().lower() == "win")
                break

    if blacklist_lookup:
        for p in players:
            hit = blacklist_lookup(p)
            if hit:
                p["blacklisted"] = True
                p["blacklist_id"] = hit.get("id")
                p["notes"] = hit.get("notes") or ""
    return players, my_win
