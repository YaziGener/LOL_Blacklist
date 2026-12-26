"""网页和采集端共用身份判断，避免离线与在线结果不一致。"""


def match(rows, player):
    puuid, sid = player.get("puuid"), player.get("summoner_id")
    name = (player.get("name") or "").strip().casefold()
    tag = (player.get("tagline") or "").strip().casefold()
    if puuid:
        for r in rows:
            if r["puuid"] == puuid:
                return r
    # 有明确冲突的强标识时不能按同名合并，否则会误报改名或同名玩家。
    by_name = []
    for r in rows:
        if puuid and r["puuid"] and puuid != r["puuid"]:
            continue
        if sid and r["summoner_id"]:
            if sid == r["summoner_id"]:
                return r
            continue
        if name and name not in ("?", "未知玩家") and name == (r["display_name"] or "").casefold():
            if tag and r["tagline"] and tag != r["tagline"].casefold():
                continue
            by_name.append(r)
    return by_name[0] if len(by_name) == 1 else None
