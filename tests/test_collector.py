"""采集端协议和离线重传。所有配对都经进程内测试服务，不访问游戏或公网。"""

import tempfile
import threading
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import Mock

import requests
from fastapi.testclient import TestClient

from cloud.api import create_app
from cloud.storage import Store
from collector.__main__ import DemoLCU, bind
from collector.monitor import Monitor
from collector.storage import Cache, Outbox
from collector.transport import Cloud, Device, PairingExpired, server_origin


class LocalTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)

    def test_only_secure_origin_and_local_demo(self):
        self.assertEqual(server_origin("http://127.0.0.1:8876/", True), "http://127.0.0.1:8876")
        self.assertEqual(server_origin("https://my.example"), "https://my.example")
        for url in [
            "http://my.example",
            "https://user@my.example",
            "https://my.example?q=1",
            "https://my.example/path",
            "http://localhost.example:8876",
        ]:
            with self.assertRaises(ValueError):
                server_origin(url)
        with self.assertRaises(ValueError):
            server_origin("https://my.example", True)

    def test_bound_credentials_cannot_follow_another_origin(self):
        path = self.root / "device.dat"
        device = Device("http://localhost:8876", "local-test-secret")
        device.save(path)
        self.assertEqual(Device.load(path), device)
        self.assertNotIn("local-test-secret", repr(device))
        with self.assertRaisesRegex(ValueError, "其他服务器"):
            bind(path, Namespace(server="http://localhost:8888", demo=True, code=None), False)

    def test_delayed_ack_does_not_erase_newer_full_result(self):
        queue = Outbox(self.root / "queue.sqlite3", threading.Event())
        sample = {
            "name": "演示",
            "kda": "-",
            "is_me": False,
            "is_me_team": True,
            "champion": "-",
            "notes": "不应上传",
            "token": "不应上传",
        }
        queue.add_game(game_id=None, mode=None, my_win=None, players=[sample], source="snapshot")
        in_flight = queue.batch()
        queue.add_game(game_id=1234, mode="CLASSIC", my_win=True, players=[sample] * 10, source="eog")
        queue.acknowledge(in_flight)
        result = queue.batch()
        self.assertEqual(len(result), 1)
        game = result[0][1]
        self.assertEqual(in_flight[0][1]["local_id"], game["local_id"])
        self.assertEqual(len(game["players"]), 10)
        self.assertNotIn("notes", game["players"][0])
        self.assertNotIn("token", game["players"][0])
        queue.acknowledge(result)
        self.assertEqual(queue.batch(), [])
        self.assertEqual(queue.games(), [{"game_id": 1234}])

    def test_batch_limit_and_backfill_dedup(self):
        queue = Outbox(self.root / "queue.sqlite3", threading.Event())
        for gid in list(range(1, 32)) + [1]:
            queue.add_game(
                game_id=gid, mode=None, my_win=True, players=[{"name": "演示"}], source="backfill"
            )
        batch = queue.batch()
        self.assertEqual(len(batch), 30)
        queue.acknowledge(batch)
        self.assertEqual([game["game_id"] for _, game in queue.batch()], [31])

    def test_offline_hit_batches(self):
        queue = Outbox(self.root / "queue.sqlite3", threading.Event())
        queue.record_hits("match", list(range(1, 102)))
        queue.record_hits("match", [2, 3])
        hits = queue.hit_batch()
        self.assertEqual(len(hits), 100)
        queue.record_hits("next", [1])
        queue.acknowledge([], hits)
        self.assertEqual(
            [(r["match_key"], r["entry_id"]) for r in queue.hit_batch()], [("match", 101), ("next", 1)]
        )

    def test_cache_rejects_conflicting_ids_and_ambiguous_names(self):
        cache = Cache(self.root / "cache.json")
        cache.replace(
            [
                {"id": 1, "display_name": "同名", "puuid": "other"},
                {"id": 2, "display_name": "同名", "puuid": "third"},
            ]
        )
        self.assertIsNone(cache.find_by_identity("new", None, "同名"))
        self.assertIsNone(cache.find_by_identity(None, None, "同名"))
        self.assertEqual(cache.find_by_identity("other", None, "新名")["id"], 1)

    def test_pick_key_stable_until_next_pick_and_no_stale_roster(self):
        monitor = Monitor(self.root, DemoLCU(), Mock())
        self.addCleanup(monitor.stop)
        monitor.on_phase("ChampSelect")
        players = [{"name": "玩家", "position": "打野", "is_me": False, "unknown": "勿上传"}]
        monitor.on_team_snapshot(None, players)
        first = monitor.state()
        self.assertNotIn("unknown", first["teammates"][0])
        monitor.on_team_snapshot(None, players)
        self.assertEqual(first["match_key"], monitor.state()["match_key"])
        monitor.on_phase("Lobby")
        monitor.on_phase("ChampSelect")
        self.assertNotEqual(first["match_key"], monitor.state()["match_key"])
        self.assertEqual(monitor.state()["teammates"], [])

    def test_failed_reply_is_not_acknowledged(self):
        cloud = Cloud(Device("http://localhost", "secret"))
        self.addCleanup(cloud.http.close)
        reply = Mock(status_code=200)
        reply.json.return_value = {"ok": True, "revision": 3, "blacklist": None}
        cloud.http.post = Mock(return_value=reply)
        with self.assertRaises(ValueError):
            cloud.sync({"revision": -1})
        reply.status_code = 307
        with self.assertRaises(requests.RequestException):
            cloud.sync({"revision": -1})
        self.assertFalse(cloud.http.post.call_args.kwargs["allow_redirects"])

    def test_reconnect_uses_bounded_backoff_and_notifies_once(self):
        notifications = []
        monitor = Monitor(self.root, DemoLCU(), Mock(), lambda *m: notifications.append(m))
        monitor.engine.start = Mock()
        monitor.stopping.wait = Mock()
        monitor.sync = Mock(side_effect=[requests.Timeout()] * 6 + [PairingExpired()])
        with self.assertRaises(PairingExpired):
            monitor.run()
        self.assertEqual(
            [c.args[0] for c in monitor.stopping.wait.call_args_list], [2, 4, 8, 16, 30, 30]
        )
        self.assertEqual(len(notifications), 1)
        self.assertTrue(monitor.stopping.is_set())

    def test_pair_sync_replay_revoke(self):
        server = "http://127.0.0.1:8876"
        store = Store(self.root / "server.sqlite3", "owner", "test-only-local")
        self.addCleanup(store.close)
        client = TestClient(create_app(store, server, web_root=None), base_url=server)
        self.addCleanup(client.close)
        headers = {"origin": server}
        login = client.post(
            "/api/login", json={"username": "owner", "password": "test-only-local"}, headers=headers
        )
        self.assertEqual(login.status_code, 200)
        code = client.post("/api/devices/pair", headers=headers).json()["code"]
        cloud = Cloud(Device(server))
        self.addCleanup(cloud.http.close)

        def send(url, *, json, headers, timeout, allow_redirects):
            self.assertFalse(allow_redirects)
            if url.endswith("/pair"):
                self.assertEqual(headers, {})
            else:
                self.assertEqual(headers, {"Authorization": "Bearer " + cloud.device.token})
            return client.post(url, json=json, headers=headers)

        cloud.http.post = send
        cloud.pair(code, "测试采集端")
        events = []
        monitor = Monitor(self.root, DemoLCU(), cloud, lambda *msg: events.append(msg))
        self.addCleanup(monitor.stop)
        engine = monitor.engine
        engine.eog_async = False
        engine.session_recheck_delay = 0
        engine._backfilled = True
        engine.lcu.set_phase("ChampSelect")
        engine.poll_once()
        monitor.sync()
        self.assertEqual(len(client.get("/api/state").json()["teammates"]), 4)
        client.post("/api/blacklist", json={"name": "开演演员王"}, headers=headers)
        monitor.sync()
        monitor.sync()
        self.assertEqual(client.get("/api/blacklist").json()[0]["hit_count"], 1)
        self.assertEqual(events, [("命中黑名单", "开演演员王")])
        # 下一局选人时断网，整个选人阶段未同步，进入游戏后再补传这次命中。
        engine.lcu.set_phase("Lobby")
        engine.poll_once()
        engine.lcu.set_phase("ChampSelect")
        engine.poll_once()
        self.assertEqual(len(monitor.outbox.hit_batch()), 1)
        engine.lcu.set_phase("InProgress")
        engine.poll_once()
        monitor.sync()
        self.assertEqual(client.get("/api/blacklist").json()[0]["hit_count"], 2)
        self.assertFalse(monitor.outbox.hit_batch())
        self.assertEqual(client.get("/api/state").json()["phase"], "InProgress")
        monitor.on_phase("PreEndOfGame")
        self.assertEqual(monitor.state()["phase"], "WaitingForStats")
        engine.lcu.set_phase("EndOfGame")
        engine.poll_once()
        self.assertEqual(monitor.state()["phase"], "EndOfGame")

        def lost_ack(*args, **kwargs):
            self.assertEqual(send(*args, **kwargs).status_code, 200)
            raise requests.Timeout()

        cloud.http.post = lost_ack
        with self.assertRaises(requests.Timeout):
            monitor.sync()
        self.assertEqual(len(monitor.outbox.batch()), 1)
        cloud.http.post = send
        restarted = Monitor(self.root, DemoLCU(), cloud)
        self.addCleanup(restarted.stop)
        self.assertEqual(restarted.cache.count(), 1)
        restarted.sync()
        self.assertEqual(restarted.outbox.batch(), [])
        history = client.get("/api/history").json()
        self.assertEqual(history["count"], 1)
        self.assertEqual(len(history["games"][0]["players"]), 10)
        device = client.get("/api/settings").json()["devices"][0]
        client.delete(f"/api/devices/{device['id']}", headers=headers)
        with self.assertRaises(PairingExpired):
            restarted.sync()
