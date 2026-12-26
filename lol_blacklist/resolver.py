"""玩家身份解析: 稳定 ID 提取、本局 ID 缓存、结算名单"名字 -> puuid"补查、英雄名。

国服客户端字段在不同模式/隐私设置下可能缺失(真机校准点, 见 README):
- 首选稳定身份 puuid / summoner_id —— 改名免疫;
- 名字(displayName/gameName/summonerName)仅用于展示与无 ID 时的兜底匹配;
- 结算时对手通常只有名字, 通过"自己最近一场对局明细"反查稳定 ID(尽力而为)。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional


@dataclass
class Identity:
    puuid: Optional[str] = None
    summoner_id: Optional[int] = None
    name: Optional[str] = None

    @property
    def has_id(self) -> bool:
        return bool(self.puuid) or bool(self.summoner_id)

    def merge(self, other: "Identity") -> "Identity":
        """用 other 补齐缺失字段, 返回新对象。"""
        return Identity(
            puuid=self.puuid or other.puuid,
            summoner_id=self.summoner_id or other.summoner_id,
            name=self.name or other.name,
        )


def _to_int(v) -> Optional[int]:
    if v is None or v == "" or v == 0:
        return None
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def identity_from(player: dict) -> Identity:
    """从 LCU 返回的玩家对象中提取稳定身份(容忍多套字段名)。

    国服实测: current-summoner/session 用 gameName(+tagLine), displayName 为空;
    结算 eog 的 players[] 用 riotIdGameName/riotIdTagLine, summonerName 为空。
    """
    puuid = player.get("puuid")
    sid = _to_int(player.get("summonerId") or player.get("summoner_id"))
    name = (player.get("riotIdGameName") or player.get("gameName")
            or player.get("summonerName") or player.get("displayName")
            or player.get("name"))
    return Identity(puuid=puuid, summoner_id=sid, name=name or None)


class RosterCache:
    """选人阶段快照的本局已知玩家 ID, 供结算时反查稳定 ID。"""

    def __init__(self):
        self._by_sid: dict[int, Identity] = {}
        self._by_puuid: dict[str, Identity] = {}
        self._by_name: dict[str, Identity] = {}

    def remember(self, ident: Identity) -> None:
        if not ident.name and not ident.has_id:
            return
        if ident.summoner_id:
            self._by_sid[int(ident.summoner_id)] = ident
        if ident.puuid:
            self._by_puuid[ident.puuid] = ident
        if ident.name:
            self._by_name[ident.name.casefold()] = ident

    def lookup(self, ident: Identity) -> Identity:
        """命中缓存则补齐稳定 ID(结算时队友名单常只有名字/部分字段)。"""
        if ident.puuid and ident.puuid in self._by_puuid:
            return self._by_puuid[ident.puuid].merge(ident)
        if ident.summoner_id and int(ident.summoner_id) in self._by_sid:
            return self._by_sid[int(ident.summoner_id)].merge(ident)
        if ident.name and ident.name.casefold() in self._by_name:
            return self._by_name[ident.name.casefold()].merge(ident)
        return ident

    def clear(self) -> None:
        self._by_sid.clear()
        self._by_puuid.clear()
        self._by_name.clear()


class GameData:
    """英雄 ID -> 名称(一次拉全表缓存)。

    实测(2026-09-19): `/lol-game-data/v1/champions/{id}` **是 404**, 而这里之前一直用的就是它
    —— 于是英雄名永远退化成"英雄{id}"(被 except 吞掉, 所以没人发现)。
    可用的批量接口:
      ✅ /lol-game-data/assets/v1/champion-summary.json   242 个, 含全部英雄(首选)
      ✅ /lol-champions/v1/owned-champions-minimal        只有已拥有的(兜底, 对手英雄可能缺)
    """

    BULK_PATHS = (
        "/lol-game-data/assets/v1/champion-summary.json",
        "/lol-champions/v1/owned-champions-minimal",
    )

    def __init__(self, lcu):
        self._lcu = lcu
        self._names: dict[int, str] = {}
        self._loaded = False

    def _load(self) -> None:
        if self._loaded:
            return
        self._loaded = True                      # 只尝试一次, 失败不再反复请求
        for path in self.BULK_PATHS:
            try:
                data = self._lcu.get(path, timeout=6.0)
            except Exception:
                continue
            if not isinstance(data, list):
                continue
            got: dict[int, str] = {}
            for it in data:
                if not isinstance(it, dict):
                    continue
                cid, name = it.get("id"), it.get("name")
                if not cid or not name:
                    continue
                try:
                    got[int(cid)] = str(name)
                except (TypeError, ValueError):
                    continue
            if got:
                self._names.update(got)
                return

    def champion_name(self, champion_id) -> str:
        if not champion_id:
            return "-"
        try:
            cid = int(champion_id)
        except (TypeError, ValueError):
            return "-"
        self._load()
        return self._names.get(cid) or f"英雄{cid}"


def enrich_from_match_history(lcu, self_puuid: str, missing: dict[str, Identity]) -> None:
    """把结算名单里有名字但无稳定 ID 的玩家, 用自己最近一场对局明细回填。

    missing: {玩家名: Identity}; 原地修改。任何失败都静默放弃(降级为名字匹配)。
    仅用于真机; FakeLCU 自带完整 ID, 不会走到这里。

    注意: 明细必须走 /v1/games/{id}。老的 .../products/lol/{puuid}/matches/{id}
    实测 404(2026-09-19 实机验证), 之前这里一直取不到数据、还被 except 静默吞掉,
    导致"对手改名也免疫"其实没生效。
    """
    if not missing or not self_puuid:
        return
    from . import matchhistory

    gid = matchhistory.latest_game_id(lcu, self_puuid)
    detail = matchhistory.get_detail(lcu, gid)
    if not detail:
        return

    by_name: dict[str, dict] = {}
    for item in detail.get("participantIdentities") or []:
        player = item.get("player") or {}
        # 国服用 gameName, 外服可能给 summonerName, 两个都建索引
        for raw in (player.get("gameName"), player.get("summonerName")):
            nm = str(raw or "")
            if not nm:
                continue
            by_name.setdefault(nm.casefold(), player)
            # Riot ID 形如 "名字#标签", 同时记一份去掉标签的
            if "#" in nm:
                by_name.setdefault(nm.split("#", 1)[0].casefold(), player)

    for name, ident in missing.items():
        player = by_name.get(str(name).casefold())
        if not player:
            continue
        if not ident.puuid and player.get("puuid"):
            ident.puuid = player.get("puuid")
        if not ident.summoner_id:
            sid = _to_int(player.get("summonerId") or player.get("summoner_id"))
            if sid:
                ident.summoner_id = sid
