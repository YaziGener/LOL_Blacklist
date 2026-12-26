"""仅用于本机演示。沿用旧版 FakeLCU 的模拟身份，让两种采集方式可以联调。"""

import time
from datetime import datetime, timedelta

from lol_blacklist.mock_server import CHAMPIONS, DEMO_SEED, ME, TEAMMATES, FakeLCU

from .models import Game, Sync
from .storage import SHANGHAI, add_entry, put_game, sync


def example_game(number, stamp, win):
    lcu = FakeLCU()
    lcu.set_phase("EndOfGame")
    result = lcu.get("/lol-end-of-game/v1/eog-stats-block")
    players = []
    for team in result["teams"]:
        for p in team["participants"]:
            stat = p["stats"]
            players.append(
                {
                    "name": p["summonerName"],
                    "puuid": p["puuid"],
                    "summoner_id": p["summonerId"],
                    "champion": CHAMPIONS[p["championId"]],
                    "is_me": p["puuid"] == ME["puuid"],
                    "kda": f"{stat['kills']} / {stat['deaths']} / {stat['assists']}",
                    "is_me_team": team["teamId"] == 100,
                }
            )
    return Game(
        game_id=number, ts=stamp, mode="CLASSIC" if win else "ARAM", my_win=win, players=players
    )


def seed(db):
    for (puuid, sid, name), tags in zip(DEMO_SEED, (["挂机", "不点浪费时间"], ["孤儿出装"])):
        add_entry(db, {"name": name, "puuid": puuid, "summoner_id": sid, "tags": tags})
    now = datetime.now(SHANGHAI)
    for n in range(3):
        put_game(db, 0, example_game(8000 + n, now - timedelta(hours=5 - n * 2), n != 1))
    db.execute("INSERT INTO devices(id,name,digest) VALUES(0,'演示电脑','demo')")
    scenario(db, "ChampSelect")


def scenario(db, phase):
    if phase == "Offline":
        db.execute("UPDATE devices SET seen=NULL WHERE id=0")
        return
    if phase not in ("Lobby", "ChampSelect", "InProgress", "EndOfGame"):
        raise ValueError("未知模拟场景")
    teammates = [
        {
            "name": p["displayName"],
            "puuid": p["puuid"],
            "summoner_id": p["summonerId"],
            "position": role,
        }
        for p, role in zip(TEAMMATES, ("上路", "打野", "下路", "辅助"))
    ]
    matches = (
        [example_game(int(time.time() * 1000), datetime.now(SHANGHAI), True)]
        if phase == "EndOfGame"
        else []
    )
    sync(
        db,
        0,
        Sync(
            connected=True,
            phase=phase,
            me=ME["displayName"],
            match_key=f"demo-{time.time_ns()}",
            teammates=teammates,
            games=matches,
        ),
    )
