"""个人版使用单个 SQLite 库。写事务覆盖一次完整同步，成功提交后才能确认收件。"""

import json
import sqlite3
import threading
import time
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from argon2 import PasswordHasher

from lol_blacklist.identity_match import match

from .models import Game, Sync

SHANGHAI = timezone(timedelta(hours=8))
ONLINE_SECONDS = 20
MAX_GAMES = 200
HASHER = PasswordHasher()
DEFAULT_REASONS = ["挂机", "孤儿出装", "开送", "低能", "不点浪费时间", "纯粹的死吗"]
PREVIOUS_WEB_DEFAULTS = ["挂机", "故意送人头", "消极游戏", "言语攻击", "干扰队友"]
SCHEMA = """
PRAGMA foreign_keys=ON;
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS owner(
    id INTEGER PRIMARY KEY CHECK(id=1), username TEXT NOT NULL, password TEXT NOT NULL,
    reasons TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS sessions(digest TEXT PRIMARY KEY, expires INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS pairing(digest TEXT PRIMARY KEY, expires INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS devices(
    id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, digest TEXT UNIQUE NOT NULL,
    seen REAL, snapshot TEXT
);
CREATE TABLE IF NOT EXISTS blacklist(
    id INTEGER PRIMARY KEY AUTOINCREMENT, puuid TEXT, summoner_id INTEGER, display_name TEXT,
    tagline TEXT, notes TEXT NOT NULL, tags TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL, last_seen_at TEXT,
    hit_count INTEGER NOT NULL DEFAULT 0 CHECK(hit_count>=0)
);
CREATE TABLE IF NOT EXISTS hits(
    match_key TEXT NOT NULL, entry_id INTEGER NOT NULL REFERENCES blacklist(id) ON DELETE CASCADE,
    ts INTEGER NOT NULL, PRIMARY KEY(match_key,entry_id)
);
CREATE TABLE IF NOT EXISTS history(
    no INTEGER PRIMARY KEY AUTOINCREMENT, game_id TEXT UNIQUE, local_key TEXT UNIQUE,
    ts TEXT NOT NULL, payload TEXT NOT NULL
);
"""


def iso(ts=None):
    return datetime.fromtimestamp(ts if ts is not None else time.time(), SHANGHAI).isoformat(
        timespec="seconds"
    )


def as_json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def upgrade_presets(reasons):
    # 仅替换未经编辑的旧默认列表。自定义列表保留名称、顺序和已删除的预设。
    if reasons == PREVIOUS_WEB_DEFAULTS:
        return DEFAULT_REASONS
    added = DEFAULT_REASONS[-1]
    return [*reasons, added] if added not in reasons and len(reasons) < 30 else reasons


class Store:
    def __init__(self, path: Path, username: str = "", password: str = ""):
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path = path
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False, timeout=10)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        if "tags" not in {r["name"] for r in self.db.execute("PRAGMA table_info(blacklist)")}:
            # 旧数据只有自由文本，不能把同名备注自动判为标签。
            with self.tx() as db:
                db.execute("BEGIN IMMEDIATE")
                db.execute("ALTER TABLE blacklist ADD COLUMN tags TEXT NOT NULL DEFAULT '[]'")
                presets = upgrade_presets(
                    json.loads(db.execute("SELECT reasons FROM owner").fetchone()[0])
                )
                db.execute("UPDATE owner SET reasons=?", (as_json(presets),))
        if not self.db.execute("SELECT 1 FROM owner").fetchone():
            if not username.strip() or len(username) > 128 or not 12 <= len(password) <= 256:
                self.db.close()
                raise ValueError("请先初始化个人账号，密码需 12 至 256 个字符")
            with self.tx() as db:
                db.execute(
                    "INSERT INTO owner VALUES(1,?,?,?,0)",
                    (username.strip(), HASHER.hash(password), as_json(DEFAULT_REASONS)),
                )

    @contextmanager
    def tx(self):
        # 同一进程内 SSE、网页操作、采集线程共用连接，避免命中计数与名单修改交错。
        with self.lock, self.db:
            yield self.db

    def close(self):
        with self.lock:
            self.db.close()

    def backup(self):
        folder = self.path.parent / "backups"
        folder.mkdir(mode=0o700, exist_ok=True)
        dest = folder / f"auto-{iso()[:10]}.sqlite3"
        if dest.exists():
            return dest
        temp = dest.with_suffix(".tmp")
        with self.lock:
            target = sqlite3.connect(temp)
            try:
                self.db.backup(target)
                if target.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise RuntimeError("备份校验未通过")
            finally:
                target.close()
            temp.replace(dest)
            for old in sorted(folder.glob("auto-????-??-??.sqlite3"))[:-7]:
                old.unlink()
        return dest


def entry_data(row):
    return {**row, "tags": json.loads(row["tags"])}


def entries(db):
    return [entry_data(r) for r in db.execute("SELECT * FROM blacklist ORDER BY id DESC")]


def update_tag(db, original, name):
    presets = json.loads(db.execute("SELECT reasons FROM owner").fetchone()[0])
    if original is not None and original not in presets:
        raise ValueError("该标签已变更，请刷新后再试")
    if name in presets:
        raise ValueError("已有同名标签")
    if original is None:
        if not name or len(presets) >= 30:
            raise ValueError("请填写标签名，最多可保存 30 个标签")
        presets.append(name)
    elif name is None:
        # 移除预设不会删除已保存的拉黑依据，玩家编辑页仍可单独取消。
        presets.remove(original)
    else:
        presets[presets.index(original)] = name
        for row in entries(db):
            if original in row["tags"]:
                tags = list(dict.fromkeys(name if tag == original else tag for tag in row["tags"]))
                db.execute("UPDATE blacklist SET tags=? WHERE id=?", (as_json(tags), row["id"]))
        changed(db)
    db.execute("UPDATE owner SET reasons=?", (as_json(presets),))
    return presets


def selected_tags(db, selected, existing=()):
    presets = json.loads(db.execute("SELECT reasons FROM owner").fetchone()[0])
    if any(tag not in presets and tag not in existing for tag in selected):
        raise ValueError("标签已被修改或移除，请重新选择")
    tags = list(dict.fromkeys(selected))
    if len(tags) > 30:
        raise ValueError("每位玩家最多选择 30 个标签")
    return tags


def revision(db):
    return db.execute("SELECT revision FROM owner").fetchone()[0]


def changed(db):
    db.execute("UPDATE owner SET revision=revision+1")


def add_entry(db, item):
    name = (item.get("name") or "").strip() or None
    tag = (item.get("tagline") or "").strip() or None
    puuid = (item.get("puuid") or "").strip() or None
    sid = item.get("summoner_id") or None
    note = (item.get("notes") or "").strip()
    if not (name or puuid or sid):
        raise ValueError("请填写有效玩家名或 ID")
    old = match(entries(db), {"name": name, "tagline": tag, "puuid": puuid, "summoner_id": sid})
    previous_tags = old["tags"] if old else []
    tags = selected_tags(db, [*previous_tags, *item.get("tags", [])], previous_tags)
    if old:
        key = old["id"]
        if old["notes"] and note not in old["notes"].split("; "):
            note = "; ".join(filter(None, (old["notes"], note)))
        else:
            note = old["notes"] or note
        if len(note) > 2000:
            raise ValueError("合并后备注超过 2000 字")
        db.execute(
            """UPDATE blacklist SET puuid=coalesce(puuid,?), summoner_id=coalesce(summoner_id,?),
                   display_name=coalesce(display_name,?), tagline=coalesce(tagline,?), notes=?, tags=? WHERE id=?""",
            (puuid, sid, name, tag, note, as_json(tags), key),
        )
    else:
        key = db.execute(
            """INSERT INTO blacklist(puuid,summoner_id,display_name,tagline,notes,tags,created_at)
                          VALUES(?,?,?,?,?,?,?)""",
            (puuid, sid, name, tag, note, as_json(tags), iso()),
        ).lastrowid
    changed(db)
    return entry_data(db.execute("SELECT * FROM blacklist WHERE id=?", (key,)).fetchone()), bool(old)


def active_device(db):
    # 另一台空闲电脑的心跳不能抢走游戏中的实时面板。
    return db.execute(
        """SELECT id,seen,snapshot FROM devices WHERE seen>? OR (id=0 AND seen IS NOT NULL)
                      ORDER BY CASE
                        WHEN json_extract(snapshot,'$.connected')=0 THEN 0
                        WHEN json_extract(snapshot,'$.phase') IN
                          ('ChampSelect','InProgress','GameStart','Reconnect','WaitingForStats','EndOfGame') THEN 2
                        ELSE 1 END DESC, seen DESC LIMIT 1""",
        (time.time() - ONLINE_SECONDS,),
    ).fetchone()


def register_hit(db, key, entry_id, ts):
    # 掉线补传和实时选人共用同一去重键，迟到的事件不能把最近命中时间倒退。
    inserted = db.execute(
        """INSERT OR IGNORE INTO hits
                          SELECT ?,id,? FROM blacklist WHERE id=?""",
        (key, int(time.time()), entry_id),
    ).rowcount
    if inserted:
        db.execute(
            """UPDATE blacklist SET hit_count=hit_count+1,
                   last_seen_at=max(coalesce(last_seen_at,''),?) WHERE id=?""",
            (iso(ts), entry_id),
        )
        changed(db)


def count_hits(db, snapshot):
    if not snapshot["connected"] or snapshot["phase"] != "ChampSelect" or not snapshot["match_key"]:
        return
    rows = entries(db)
    for player in snapshot["teammates"]:
        hit = match(rows, player)
        if hit:
            register_hit(db, snapshot["match_key"], hit["id"], time.time())


def recheck(db):
    active = active_device(db)
    if active:
        count_hits(db, json.loads(active["snapshot"]))


def put_game(db, device_id: int, game: Game, *, number=None):
    payload = game.model_dump(mode="json")
    stamp = game.ts
    if not stamp.tzinfo:
        stamp = stamp.replace(tzinfo=SHANGHAI)
    payload["ts"] = stamp.astimezone(SHANGHAI).isoformat(timespec="seconds")
    gid = str(game.game_id) if game.game_id else None
    local_key = f"{device_id}:{game.local_id}" if game.local_id else None
    existing = db.execute(
        "SELECT * FROM history WHERE game_id=? OR local_key=? ORDER BY game_id IS NULL",
        (gid, local_key),
    ).fetchall()
    if existing:
        row = existing[0]
        previous = json.loads(row["payload"])
        if number is not None:
            raise ValueError("导入文件含重复对局")
        if gid and any(r["game_id"] and gid != r["game_id"] for r in existing):
            raise ValueError("同一采集标识与多个对局冲突")
        # 先收到快照、后收到完整结算或历史补录时，保留较完整名单和真实对局编号。
        if len(payload["players"]) < len(previous["players"]):
            payload["players"] = previous["players"]
            payload["source"] = previous["source"]
        payload["local_id"] = previous["local_id"] or game.local_id
        for key in ("game_id", "my_win", "mode"):
            if payload.get(key) is None:
                payload[key] = previous.get(key)
        if previous["source"] != "backfill" and game.source == "backfill":
            payload["source"] = previous["source"]
        if game.source != "backfill":
            payload["ts"] = previous["ts"]
        if len(existing) > 1:
            db.execute("DELETE FROM history WHERE no=?", (existing[1]["no"],))
        db.execute(
            """UPDATE history SET game_id=coalesce(game_id,?),local_key=coalesce(local_key,?),
                   ts=?,payload=? WHERE no=?""",
            (gid, local_key, payload["ts"], as_json(payload), row["no"]),
        )
    else:
        db.execute(
            "INSERT INTO history(no,game_id,local_key,ts,payload) VALUES(?,?,?,?,?)",
            (number, gid, local_key, payload["ts"], as_json(payload)),
        )


def sync(db, device_id: int, body: Sync):
    snapshot = body.model_dump(exclude={"games", "revision", "pending_hits"})
    for hit in body.pending_hits:
        stamp = hit.ts if hit.ts.tzinfo else hit.ts.replace(tzinfo=SHANGHAI)
        register_hit(db, hit.match_key, hit.entry_id, min(stamp.timestamp(), time.time()))
    if not snapshot["connected"] or snapshot["phase"] not in (
        "ChampSelect",
        "GameStart",
        "InProgress",
        "Reconnect",
    ):
        snapshot["teammates"] = []
    previous = active_device(db)
    db.execute(
        "UPDATE devices SET snapshot=?,seen=? WHERE id=?", (as_json(snapshot), time.time(), device_id)
    )
    count_hits(db, snapshot)
    for game in body.games:
        put_game(db, device_id, game)
    if body.games:
        db.execute(
            "DELETE FROM history WHERE no IN (SELECT no FROM history ORDER BY ts DESC,no DESC LIMIT -1 OFFSET ?)",
            (MAX_GAMES,),
        )
        db.execute("DELETE FROM hits WHERE ts<?", (time.time() - 90 * 86400,))
    latest = active_device(db)
    return not previous or previous["id"] != latest["id"] or previous["snapshot"] != latest["snapshot"]


def annotated(player, rows):
    r = match(rows, player)
    known = (
        player.get("puuid")
        or player.get("summoner_id")
        or player.get("name") not in (None, "", "?", "未知玩家")
    )
    return {
        **player,
        "blacklisted": bool(r),
        "blacklist_id": r["id"] if r else None,
        "notes": r["notes"] if r else "",
        "tags": r["tags"] if r else [],
        "hit_count": r["hit_count"] if r else 0,
        "state": "hit" if r else ("safe" if known else "unknown"),
    }


def games(db, keyword="", limit=MAX_GAMES, *, raw=False):
    data = [
        dict(json.loads(r["payload"]), no=r["no"])
        for r in db.execute("SELECT no,payload FROM history ORDER BY ts DESC,no DESC")
    ]
    if raw:
        return data
    rows = entries(db)

    def identity(p):
        return p.get("puuid") or p.get("summoner_id") or (p["name"] or "?").casefold()

    counts = Counter(k for g in data for k in {identity(p) for p in g["players"]})
    result = []
    for game in data:
        if keyword and not any(
            keyword.casefold() in (p["name"] or "").casefold() for p in game["players"]
        ):
            continue
        for p in game["players"]:
            p.update(annotated(p, rows), meet=counts[identity(p)])
        result.append(game)
        if len(result) >= limit:
            break
    return result


def current(db, demo):
    live = active_device(db)
    snapshot = json.loads(live["snapshot"]) if live else {}
    seen = live["seen"] if live else db.execute("SELECT max(seen) FROM devices").fetchone()[0]
    rows = entries(db)
    last = games(db, limit=1)
    return {
        "demo": demo,
        "online": bool(live),
        "connected": snapshot.get("connected", False),
        "me": snapshot.get("me", ""),
        "phase": snapshot.get("phase"),
        "last_seen_at": iso(seen) if seen else None,
        "teammates": [annotated(p, rows) for p in snapshot.get("teammates", [])],
        "last_game": last[0] if last else None,
    }
