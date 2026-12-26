"""只读旧版 JSON 或网页版导出包。整批验证成功才写入空库。"""

import json
import sqlite3
from pathlib import Path

from pydantic import Field, ValidationError

from .models import Game, Identifier, Name, Notes, Payload, Reasons, Tags
from .storage import MAX_GAMES, Store, as_json, changed, iso, put_game, upgrade_presets


class LegacyEntry(Payload):
    id: Identifier = Field(gt=0)
    puuid: Name | None = None
    summoner_id: Identifier | None = None
    display_name: Name | None = None
    tagline: Name | None = None
    notes: Notes | None = ""
    tags: Tags = Field(default_factory=list)
    created_at: Name | None = None
    last_seen_at: Name | None = None
    hit_count: Identifier = 0


class LegacyGame(Game):
    no: Identifier = Field(gt=0)


def read_json(file):
    if not file.is_file():
        raise ValueError(f"缺少数据文件 {file.name}")
    return json.loads(file.read_text(encoding="utf-8-sig"))


def migrate(store: Store, source: Path):
    if not source.exists():
        raise ValueError("找不到数据目录或导出文件")
    try:
        reasons = None
        if source.is_dir():
            items = read_json(source / "blacklist.json")["items"]
            history = source / "blacklist_history.json"
            matches = read_json(history)["games"] if history.is_file() else []
        else:
            bundle = read_json(source)
            if bundle["version"] not in (1, 2):
                raise ValueError("不支持的导出版本")
            items = bundle["blacklist"]["items"]
            matches = bundle["history"]["games"]
            reasons = Reasons(reasons=bundle["reasons"]).reasons
            if bundle["version"] == 1:
                reasons = upgrade_presets(reasons)
        if not isinstance(items, list) or not isinstance(matches, list):
            raise TypeError("黑名单和对局必须是列表")
        if len(matches) > MAX_GAMES:
            raise ValueError(f"超过当前保留上限 {MAX_GAMES} 局，已中止以避免丢失旧记录")
        rows = [LegacyEntry.model_validate(r) for r in items]
        games = []
        for game in matches:
            # 桌面旧数据可能没有任何对局 ID。Web 导出已有标识，导回时保留原值。
            if source.is_dir() and not game.get("local_id"):
                game = {**game, "local_id": f"legacy-{game['no']}"}
            games.append(LegacyGame.model_validate(game))
    except (ValidationError, TypeError, KeyError, json.JSONDecodeError) as exc:
        raise ValueError("数据格式不符合要求，未执行导入。请检查原始 JSON 字段。") from exc

    try:
        with store.tx() as db:
            if db.execute("SELECT 1 FROM blacklist UNION ALL SELECT 1 FROM history LIMIT 1").fetchone():
                raise ValueError("目标已有数据。请使用空库，避免覆盖当前记录")
            for row in rows:
                if not (row.display_name or row.summoner_id or row.puuid):
                    raise ValueError(f"条目 {row.id} 缺少玩家身份")
                db.execute(
                    """INSERT INTO blacklist(id,puuid,summoner_id,display_name,tagline,notes,tags,
                              created_at,last_seen_at,hit_count) VALUES(?,?,?,?,?,?,?,?,?,?)""",
                    (
                        row.id,
                        row.puuid,
                        row.summoner_id,
                        row.display_name,
                        row.tagline,
                        row.notes or "",
                        as_json(list(dict.fromkeys(row.tags))),
                        row.created_at or iso(),
                        row.last_seen_at,
                        row.hit_count,
                    ),
                )
            for record in games:
                game = Game.model_validate(record.model_dump(exclude={"no"}))
                put_game(db, 0, game, number=record.no)
            if reasons is not None:
                db.execute("UPDATE owner SET reasons=?", (as_json(reasons),))
            changed(db)
            if db.execute("SELECT count(*) FROM blacklist").fetchone()[0] != len(rows) or db.execute(
                "SELECT count(*) FROM history"
            ).fetchone()[0] != len(games):
                raise ValueError("导入后数量不符，已取消整批操作")
    except sqlite3.IntegrityError as exc:
        raise ValueError("发现重复记录或无效字段，整批已回滚") from exc
    return len(rows), len(games)
