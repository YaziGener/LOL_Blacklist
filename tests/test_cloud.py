import json
import sqlite3
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

from fastapi.testclient import TestClient

from cloud.api import create_app, export_data
from cloud.auth import check_origin
from cloud.migration import migrate
from cloud.storage import PREVIOUS_WEB_DEFAULTS, Store, entries, games, iso
from lol_blacklist.blacklist import Blacklist
from lol_blacklist.history import History

SITE = "https://lol.example.com"
LOGIN = {"username": "test", "password": "temporary-password-123"}


class CloudTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = Store(self.root / "web.sqlite3", **LOGIN)
        self.addCleanup(self.store.close)
        self.app = create_app(self.store, SITE, web_root=None)
        self.browser = self.client()

    def client(self):
        c = TestClient(self.app, base_url=SITE, headers={"origin": SITE})
        self.addCleanup(c.close)
        return c

    def login(self):
        result = self.browser.post("/api/login", json=LOGIN)
        self.assertEqual(result.status_code, 200)
        return result

    def paired(self):
        self.login()
        code = self.browser.post("/api/devices/pair", json={}).json()["code"]
        resp = self.browser.post("/api/collector/pair", json={"name": "卧室电脑", "code": code})
        self.assertEqual(resp.status_code, 200)
        return {"Authorization": "Bearer " + resp.json()["token"]}

    def test_private_routes_and_origin_policy(self):
        for url in ("state", "history", "blacklist", "settings", "export"):
            self.assertEqual(self.browser.get("/api/" + url).status_code, 401)
        self.assertEqual(self.browser.get("/events").status_code, 401)
        self.assertEqual(
            self.browser.post(
                "/api/login", headers={"Origin": "https://example.org"}, json=LOGIN
            ).status_code,
            403,
        )
        self.assertEqual(
            self.browser.get("/api/session", headers={"Host": "example.org"}).status_code, 403
        )
        self.assertEqual(
            self.browser.post("/api/login", json={**LOGIN, "password": "x"}).status_code, 401
        )
        self.assertNotIn(
            LOGIN["password"], self.browser.post("/api/login", json={**LOGIN, "extra": "value"}).text
        )
        with self.assertRaises(ValueError):
            check_origin("http://lol.example.com")
        with self.assertRaises(ValueError):
            create_app(self.store, SITE, demo=True)
        cookies = self.login().headers["set-cookie"].lower()
        for attr in ("httponly", "secure", "samesite=strict", "__host-"):
            self.assertIn(attr, cookies)
        for route in (
            "/api/logs",
            "/api/settings/storage",
            "/api/settings/open",
            "/api/demo/phase",
            "/docs",
            "/openapi.json",
        ):
            self.assertEqual(self.browser.get(route).status_code, 404)
        self.assertEqual(
            self.browser.post("/api/collector/sync", json={"connected": True}).status_code, 401
        )
        self.assertEqual(self.browser.get("/api/export").headers["cache-control"], "no-store")

    def test_throttled_login(self):
        for _ in range(12):
            self.browser.post("/api/login", json={**LOGIN, "password": "wrong"})
        self.assertEqual(self.browser.post("/api/login", json=LOGIN).status_code, 429)

    def test_password_logout_and_expiration(self):
        self.login()
        mobile = self.client()
        mobile.post("/api/login", json=LOGIN)
        response = self.browser.post(
            "/api/password", json={"old_password": LOGIN["password"], "new_password": "updated-123456"}
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(mobile.get("/api/state").status_code, 401)
        self.assertEqual(self.browser.get("/api/state").status_code, 200)
        self.assertEqual(mobile.post("/api/login", json=LOGIN).status_code, 401)
        self.browser.post("/api/logout", json={})
        self.assertFalse(self.browser.get("/api/session").json()["authenticated"])
        self.browser.post("/api/login", json={**LOGIN, "password": "updated-123456"})
        with self.store.tx() as db:
            db.execute("UPDATE sessions SET expires=0")
        self.assertFalse(self.browser.get("/api/session").json()["authenticated"])

    def test_pairing_expiry_reissue_and_revoke(self):
        self.login()

        def issue():
            return self.browser.post("/api/devices/pair", json={}).json()["code"]

        def pair(code):
            return self.browser.post("/api/collector/pair", json={"name": "电脑", "code": code})

        old = issue()
        code = issue()
        self.assertEqual(pair(old).status_code, 401)
        with self.store.tx() as db:
            db.execute("UPDATE pairing SET expires=0")
        self.assertEqual(pair(code).status_code, 401)
        code = issue()
        device = pair(code).json()
        self.assertEqual(pair(code).status_code, 401)
        h = {"authorization": "Bearer " + device["token"]}
        self.assertEqual(self.client().get("/api/export", headers=h).status_code, 401)
        self.assertNotIn(device["token"], self.browser.get("/api/settings").text)
        self.assertEqual(self.browser.delete(f"/api/devices/{device['device_id']}").status_code, 200)
        self.assertEqual(
            self.browser.post("/api/collector/sync", json={"connected": True}, headers=h).status_code,
            401,
        )

    def test_identities_bulk_and_rechecks(self):
        h = self.paired()
        c = self.browser
        rows = c.post(
            "/api/blacklist/bulk", json={"text": "1. 风#123\n2. 风#456\n风#123\n12345", "notes": "挂机"}
        ).json()
        self.assertEqual(rows["counts"], {"parsed": 3, "added": 3, "updated": 0, "failed": 0})
        self.assertEqual(c.post("/api/blacklist", json={"name": "  "}).status_code, 400)
        self.assertEqual(
            c.post(
                "/api/blacklist/bulk", json={"text": "\n".join(str(i) for i in range(501))}
            ).status_code,
            400,
        )
        body = {
            "connected": True,
            "phase": "ChampSelect",
            "match_key": "league-1",
            "teammates": [
                {"name": "风"},
                {"name": "树", "puuid": "a"},
                {"name": "树", "puuid": "b"},
                {},
            ],
        }
        res = c.post("/api/collector/sync", headers=h, json=body).json()
        self.assertEqual(len(res["blacklist"]), 3)
        self.assertIsNone(
            c.post("/api/collector/sync", headers=h, json={**body, "revision": res["revision"]}).json()[
                "blacklist"
            ]
        )
        row = c.post("/api/blacklist", json={"name": "树", "puuid": "b"}).json()
        key = row["id"]
        c.patch(f"/api/blacklist/{key}", json={"notes": "更改备注"})
        team = c.get("/api/state").json()["teammates"]
        self.assertEqual([p["state"] for p in team], ["safe", "safe", "hit", "unknown"])
        self.assertEqual(team[2]["notes"], "更改备注")
        self.assertEqual(team[2]["hit_count"], 1)
        self.assertEqual(c.get("/api/blacklist?q=更改").json()[0]["id"], key)
        c.delete(f"/api/blacklist/{key}")
        self.assertEqual(c.get("/api/state").json()["teammates"][2]["state"], "safe")
        self.assertEqual(c.patch(f"/api/blacklist/{key}", json={"notes": "test"}).status_code, 404)

    def test_tag_editing_and_sync(self):
        headers = self.paired()
        c = self.browser
        url = "/api/settings/tags"
        defaults = ["挂机", "孤儿出装", "开送", "低能", "不点浪费时间", "纯粹的死吗"]
        self.assertEqual(c.get("/api/settings").json()["reasons"], defaults)
        result = c.patch(url, json={"name": " 乱抢位置 "})
        self.assertEqual(result.json()["reasons"], [*defaults, "乱抢位置"])
        self.assertEqual(c.patch(url, json={"name": "挂机"}).status_code, 409)
        row = c.post(
            "/api/blacklist",
            json={"name": "玩家甲", "notes": "乱抢位置", "tags": ["开送", "乱抢位置", "开送"]},
        ).json()
        self.assertEqual(row["tags"], ["开送", "乱抢位置"])
        bulk = c.post(
            "/api/blacklist/bulk", json={"text": "玩家甲,玩家乙", "tags": ["纯粹的死吗", "乱抢位置"]}
        ).json()
        self.assertEqual(bulk["updated"][0]["tags"], ["开送", "乱抢位置", "纯粹的死吗"])
        self.assertEqual(bulk["added"][0]["tags"], ["纯粹的死吗", "乱抢位置"])
        body = {
            "connected": True,
            "phase": "ChampSelect",
            "match_key": "match",
            "teammates": [{"name": "玩家甲"}],
            "games": [{"game_id": 1, "ts": iso(), "players": [{"name": "玩家甲"}]}],
        }
        revision = c.post("/api/collector/sync", headers=headers, json=body).json()["revision"]
        change = {"original": "乱抢位置", "name": "抢位置"}
        self.assertEqual(c.patch(url, json=change).status_code, 200)
        self.assertEqual(c.patch(url, json=change).status_code, 409)
        player = c.get("/api/state").json()["teammates"][0]
        self.assertEqual(player["tags"], ["开送", "抢位置", "纯粹的死吗"])
        self.assertEqual(player["notes"], "乱抢位置")
        history = c.get("/api/history").json()["games"][0]
        self.assertEqual(history["players"][0]["tags"], player["tags"])
        refreshed = c.post("/api/collector/sync", headers=headers, json={**body, "revision": revision})
        self.assertTrue(all("抢位置" in r["tags"] for r in refreshed.json()["blacklist"]))
        self.assertEqual(len(c.get("/api/blacklist?q=抢位置").json()), 2)
        self.assertEqual(c.patch(url, json={"original": "抢位置"}).status_code, 200)
        entry = f"/api/blacklist/{row['id']}"
        self.assertEqual(c.patch(entry, json={"notes": "手写"}).json()["tags"], player["tags"])
        self.assertEqual(c.patch(entry, json={"tags": ["乱抢位置"]}).status_code, 409)
        self.assertEqual(c.patch(entry, json={"tags": []}).json()["notes"], "手写")
        self.assertEqual(c.get("/api/blacklist?q=抢位置").json()[0]["display_name"], "玩家乙")
        export = c.get("/api/export").json()
        data = self.root / "tags.json"
        data.write_text(json.dumps(export))
        with closing(Store(self.root / "copy.sqlite3", **LOGIN)) as copy:
            self.assertEqual(migrate(copy, data), (2, 1))
            with copy.tx() as db:
                self.assertEqual(export_data(db), export)

    def test_upgrading_web_tags_preserves_free_text(self):
        self.login()
        self.browser.post("/api/blacklist", json={"name": "测试", "notes": "挂机、开送"})
        old = self.browser.get("/api/export").json()
        old["version"] = 1
        old["blacklist"]["items"][0].pop("tags")
        old["reasons"] = ["自定义"]
        data = self.root / "v1.json"
        data.write_text(json.dumps(old))
        path = self.root / "v1.sqlite3"
        with closing(Store(path, **LOGIN)) as source:
            migrate(source, data)
            with source.tx() as db:
                self.assertEqual(export_data(db)["reasons"], ["自定义", "纯粹的死吗"])
                db.execute("ALTER TABLE blacklist DROP COLUMN tags")
                db.execute("UPDATE owner SET reasons=?", (json.dumps(PREVIOUS_WEB_DEFAULTS),))
        with closing(Store(path)) as upgraded, upgraded.tx() as db:
            record = entries(db)[0]
            self.assertEqual(record["notes"], "挂机、开送")
            self.assertEqual(record["tags"], [])
            self.assertEqual(
                export_data(db)["reasons"],
                ["挂机", "孤儿出装", "开送", "低能", "不点浪费时间", "纯粹的死吗"],
            )

    def test_offline_and_duplicate_heartbeats(self):
        h = self.paired()
        row = self.browser.post("/api/blacklist", json={"name": "风"}).json()
        body = {
            "connected": True,
            "phase": "ChampSelect",
            "match_key": "game-1",
            "teammates": [{"name": "风"}],
        }

        def send(payload):
            return self.browser.post("/api/collector/sync", headers=h, json=payload).status_code

        with ThreadPoolExecutor(4) as pool:
            self.assertEqual(list(pool.map(send, [body] * 6)), [200] * 6)
        before = self.browser.get("/api/blacklist").json()[0]
        self.assertEqual(before["hit_count"], 1)
        hits = [
            {"match_key": key, "entry_id": row["id"], "ts": iso(time.time() - 600)}
            for key in ("game-1", "game-2")
        ]
        for _ in range(2):
            self.assertEqual(send({"connected": False, "pending_hits": hits}), 200)
        after = self.browser.get("/api/blacklist").json()[0]
        self.assertEqual(after["hit_count"], 2)
        self.assertEqual(after["last_seen_at"], before["last_seen_at"])
        self.assertEqual(send(body), 200)
        with self.store.tx() as db:
            db.execute("UPDATE devices SET seen=seen-30")
        state = self.browser.get("/api/state").json()
        self.assertFalse(state["online"])
        self.assertFalse(state["connected"])
        self.assertEqual(state["teammates"], [])
        self.assertIsNotNone(state["last_seen_at"])

    def test_idle_computer_does_not_displace_active_match(self):
        first = self.paired()
        second = self.paired()
        self.browser.post(
            "/api/collector/sync",
            headers=first,
            json={"connected": True, "phase": "ChampSelect", "me": "游戏中"},
        )
        self.browser.post(
            "/api/collector/sync",
            headers=second,
            json={"connected": True, "phase": "Lobby", "me": "空闲"},
        )
        self.assertEqual(self.browser.get("/api/state").json()["me"], "游戏中")

    def test_game_merge_and_rollback(self):
        h = self.paired()
        game = {
            "game_id": None,
            "local_id": "a",
            "ts": iso(),
            "players": [{"name": "甲"}],
            "source": "snapshot",
        }

        def sync(*matches):
            return self.browser.post(
                "/api/collector/sync", json={"connected": True, "games": list(matches)}, headers=h
            )

        self.assertEqual(sync(game).status_code, 200)
        full = {
            **game,
            "game_id": 101,
            "players": [{"name": "甲"}, {"name": "乙"}],
            "source": "eog",
            "my_win": False,
        }
        self.assertEqual(sync(full, full, game).status_code, 200)
        history = self.browser.get("/api/history?q=乙").json()
        self.assertEqual(history["count"], 1)
        self.assertEqual(len(history["games"][0]["players"]), 2)
        self.assertFalse(history["games"][0]["my_win"])
        self.assertEqual(
            sync({**full, "local_id": "b", "game_id": 102}, {**full, "game_id": 103}).status_code, 400
        )
        self.assertEqual(self.browser.get("/api/history").json()["count"], 1)
        self.assertEqual(sync({**full, "local_id": "new", "game_id": "101"}).status_code, 200)
        self.assertEqual(self.browser.get("/api/history").json()["count"], 1)

    def test_migrate_export_and_snapshot(self):
        src = self.root / "old"
        old = Blacklist(src / "blacklist.json")
        old.add(display_name="回忆", tagline="888", notes="备注", puuid="xyz")
        old.register_hit(1)
        hist = History(src / "blacklist_history.json")
        hist.add_game(
            game_id=None, players=[{"name": "回忆", "puuid": "xyz", "kda": "2 / 1 / 3"}], my_win=False
        )
        original = (src / "blacklist.json").read_bytes()
        self.assertEqual(migrate(self.store, src), (1, 1))
        self.assertEqual((src / "blacklist.json").read_bytes(), original)
        with self.assertRaises(ValueError):
            migrate(self.store, src)
        self.login()
        self.browser.put("/api/settings", json={"reasons": [" 备注 ", "挂机", "挂机"]})
        export = self.browser.get("/api/export").json()
        self.assertEqual(set(export), {"version", "blacklist", "history", "reasons"})
        self.assertEqual(export["reasons"], ["备注", "挂机"])
        data = self.root / "export.json"
        data.write_text(json.dumps(export))
        other = Store(self.root / "other.sqlite3", **LOGIN)
        self.addCleanup(other.close)
        self.assertEqual(migrate(other, data), (1, 1))
        with other.tx() as db:
            self.assertEqual(export_data(db), export)
            self.assertEqual(entries(db)[0]["hit_count"], 1)
            self.assertTrue(games(db)[0]["players"][0]["blacklisted"])
        backup = self.store.backup()
        with closing(sqlite3.connect(backup)) as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(db.execute("SELECT count(*) FROM history").fetchone()[0], 1)

    def test_migration_rejects_partial_data(self):
        path = self.root / "blacklist.json"
        path.write_text(
            json.dumps({"items": [{"id": 1, "display_name": "甲"}, {"id": 1, "display_name": "乙"}]})
        )
        with self.assertRaises(ValueError):
            migrate(self.store, self.root)
        with self.store.tx() as db:
            self.assertEqual(entries(db), [])
