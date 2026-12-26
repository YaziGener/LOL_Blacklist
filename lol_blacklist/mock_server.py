"""演示用内存 LCU(FakeLCU)。

实现与真机 RealLCU 完全相同的 BaseLCU 接口, 但不发任何网络请求 ——
无需启动游戏客户端即可走通完整闭环, 用于开发期验证与演示:
    选人(命中黑名单提醒) -> 对局 -> 结算(一键拉黑) -> 再选人(命中次数+1)

所有玩家都自带 puuid/summonerId, 因此不会触发"战绩回查"分支(那是真机专属)。
"""
from __future__ import annotations

from .lcu import BaseLCU, LCUError

ME = {"summonerId": 10001, "puuid": "puuid-self-10001", "displayName": "演示召唤师我"}

TEAMMATES = [
    {"summonerId": 2001, "puuid": "puuid-actor-2001", "displayName": "开演演员王", "cellId": 1},
    {"summonerId": 2002, "puuid": "puuid-troll-2002", "displayName": "峡谷摆烂王", "cellId": 2},
    {"summonerId": 2003, "puuid": "puuid-decent-2003", "displayName": "认真对线中", "cellId": 3},
    {"summonerId": 2004, "puuid": "puuid-win-2004", "displayName": "不送包赢", "cellId": 4},
]

ENEMIES = [
    {"summonerId": 3001, "puuid": "puuid-afk-3001", "displayName": "对面送头怪"},
    {"summonerId": 3002, "puuid": "puuid-flame-3002", "displayName": "远古喷子"},
    {"summonerId": 3003, "puuid": "puuid-car-3003", "displayName": "演员公会一号"},
    {"summonerId": 3004, "puuid": "puuid-cs-3004", "displayName": "补刀稳健哥"},
    {"summonerId": 3005, "puuid": "puuid-gg-3005", "displayName": "白给大师"},
]

CHAMPIONS = {1: "安妮", 2: "奥拉夫", 3: "盲僧", 4: "卡牌大师", 5: "艾希", 6: "布里茨"}

# 演示剧本预置进黑名单的两位(触发"选人命中提醒")
DEMO_SEED = [
    ("puuid-actor-2001", 2001, "开演演员王"),
    ("puuid-troll-2002", 2002, "峡谷摆烂王"),
]

KDA = {
    2001: (1, 9, 2), 2002: (0, 8, 0), 2003: (7, 3, 12), 2004: (5, 4, 9),
    3001: (3, 6, 2), 3002: (2, 5, 3), 3003: (9, 2, 4), 3004: (6, 3, 8), 3005: (4, 7, 3),
    10001: (11, 2, 7),
}


class FakeLCU(BaseLCU):
    """内存版客户端: 用 phase 状态控制各端点可读性。"""

    def __init__(self):
        self.phase = "None"
        self.champ_select_game_id = 0
        self._all = TEAMMATES + ENEMIES
        self._by_sid = {m["summonerId"]: m for m in self._all}

    def set_phase(self, phase: str) -> None:
        self.phase = phase
        if phase == "ChampSelect":
            # 每次进入选人视为新一局(真机由客户端 gameId 区分)
            self.champ_select_game_id += 1

    # ------------------------------------------------------------------ endpoints
    def get(self, path: str, params: dict | None = None, timeout: float = 5.0):
        if path == "/lol-gameflow/v1/gameflow-phase":
            return self.phase
        if path == "/lol-summoner/v1/current-summoner":
            return dict(ME)
        if path == "/lol-champ-select/v1/session":
            if self.phase != "ChampSelect":
                raise LCUError("LCU 404: /lol-champ-select/v1/session")
            my_team = [dict(ME, cellId=0)] + [dict(m) for m in TEAMMATES]
            return {"localPlayerCellId": 0, "myTeam": my_team, "actions": [],
                    "gameId": 100000 + self.champ_select_game_id}
        if path.startswith("/lol-summoner/v1/summoners/"):
            sid = int(path.rsplit("/", 1)[1])
            if sid == ME["summonerId"]:
                return dict(ME)
            m = self._by_sid.get(sid)
            if m is None:
                raise LCUError("LCU 404: summoner")
            return {"summonerId": m["summonerId"], "puuid": m["puuid"],
                    "displayName": m["displayName"]}
        if path == "/lol-end-of-game/v1/eog-stats-block":
            if self.phase != "EndOfGame":
                raise LCUError("LCU 404: /lol-end-of-game/v1/eog-stats-block")
            return self._eog_block()
        if path.startswith("/lol-game-data/v1/champions/"):
            cid = int(path.rsplit("/", 1)[1])
            name = CHAMPIONS.get(cid)
            if name is None:
                raise LCUError("LCU 404: champion")
            return {"id": cid, "name": name}
        raise LCUError(f"LCU 404: {path}")

    # ------------------------------------------------------------------ payloads
    def _participant(self, m: dict, kda: tuple[int, int, int]) -> dict:
        return {
            "summonerName": m.get("displayName", m.get("gameName", "?")),
            "summonerId": m["summonerId"],
            "puuid": m["puuid"],
            "championId": _champ_for(m["summonerId"]),
            "stats": {"kills": kda[0], "deaths": kda[1], "assists": kda[2]},
        }

    def _eog_block(self) -> dict:
        my_team = [dict(ME)] + [dict(m) for m in TEAMMATES]
        return {
            "gameId": 987654,
            "gameMode": "CLASSIC",
            "teams": [
                {"teamId": 100, "win": True,
                 "participants": [self._participant(m, KDA[m["summonerId"]]) for m in my_team]},
                {"teamId": 200, "win": False,
                 "participants": [self._participant(m, KDA[m["summonerId"]]) for m in ENEMIES]},
            ],
        }


def _champ_for(sid: int) -> int:
    return {10001: 6, 2001: 1, 2002: 2, 2003: 3, 2004: 4,
            3001: 5, 3002: 4, 3003: 3, 3004: 2, 3005: 1}.get(sid, 1)
