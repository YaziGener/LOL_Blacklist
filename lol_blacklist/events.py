"""对局阶段状态机与黑名单联动。

安全红线(设计原则):
- 只做只读轮询 GET /lol-gameflow/v1/gameflow-phase, 每秒 1 次;
- 进 ChampSelect → 读选人 session, 检查本队队友是否命中黑名单 → 交 UI 提醒;
- 进 EndOfGame → 读结算名单, 组装 10 人清单 → 交 UI "一键拉黑";
- 绝不代替用户做任何客户端操作。

国服真实结构(2026-09 真机实测校准):
- 结算名单在 eog-stats-block 的 teams[].players(不是 participants), 每人含
  riotIdGameName / riotIdTagLine / summonerId / puuid / championName / stats;
- 队伍胜负看 teams[].isWinningTeam; 自己看 player.isLocalPlayer;
- 统计为全大写键: CHAMPIONS_KILLED / NUM_DEATHS / ASSISTS。
同时兼容 Riot 外服旧结构与本项目演示数据(小写键 / win / participants)。
"""
from __future__ import annotations

import json
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Optional

from . import applog
from .blacklist import Blacklist
from .lcu import BaseLCU, LCUError
from . import matchhistory
from .resolver import GameData, Identity, RosterCache, identity_from

POLL_INTERVAL = 1.0     # 阶段轮询间隔(秒)
DOWN_INTERVAL = 2.0     # 客户端不可用时重试间隔

# 结算数据获取: 国服结算界面先进入 PreEndOfGame(此时 eog 接口还是 404),
# 因此这几个阶段出现就应立即开始抓取, 且抓取必须在后台线程(不能阻塞阶段轮询)。
EOG_TRIGGER_PHASES = {"PreEndOfGame", "WaitingForStats", "EndOfGame"}
EOG_FAST_WINDOW = 8.0        # 第一阶段: 快速尝试窗口(秒) —— 尽快拿到完整名单
EOG_FAST_INTERVAL = 0.8      # 快速重试间隔
EOG_COMPLETE_TIMEOUT = 120.0  # 兜底后继续补齐完整名单的总时限(秒)
EOG_SLOW_INTERVAL = 2.0      # 补齐阶段重试间隔
EOG_HTTP_TIMEOUT = 3.0       # 单次请求超时(秒) —— 避免客户端无响应时拖死

SESSION_WAIT_SECONDS = 12      # 进入选人后等待 session 就绪的最长时间
SESSION_RECHECK_DELAY = 1.2    # 二次读取前的等待(进选人瞬间字段可能不全)
SESSION_MISS_LIMIT = 5         # 连续 404 次数上限(超过视为已离开选人)
NAME_RESOLVE_TIMEOUT = 2.5     # 单个玩家名字反查超时(秒)

POSITION_ZH = {"top": "上单", "jungle": "打野", "middle": "中单",
               "bottom": "下路", "utility": "辅助"}


def _u(stats: dict, *keys) -> int:
    """从统计字典取值(兼容大写/小写多套字段名)。"""
    for k in keys:
        v = stats.get(k)
        if v is not None:
            try:
                return int(v)
            except (TypeError, ValueError):
                return 0
    return 0


class BlacklistEngine:
    """监听客户端阶段变化并驱动黑名单动作。UI(WebUI/旧 App)以回调方式接入, 与界面解耦。"""

    def __init__(self, lcu: BaseLCU, repo: Blacklist, app, *, debug: bool = False):
        self.lcu = lcu
        self.repo = repo
        self.app = app
        self.debug = debug
        self.roster = RosterCache()        # 本局已知玩家 ID(选人时建立, 结算时反查)
        self.gamedata = GameData(lcu)
        self.me: Optional[Identity] = None  # 自己(当前召唤师)
        self.last_game: dict = {}           # 最近一次结算清单(供"最近结算名单"复看)
        self._counted: set[int] = set()     # 本局已计数的黑名单 id(避免复查/重试重复 +1)
        self._check_key = None              # 本局选人的标识(gameId), 用于区分"新一局"
        self._team_snapshot: list[dict] = []  # 选人时记录的我方名单(结算兜底用)
        self._eog_thread: Optional[threading.Thread] = None
        self.eog_async = True               # 真机异步抓取(不阻塞轮询); 自测可置 False 走同步
        self.eog_state = "idle"             # idle/fetching/fallback/complete/failed
        self.eog_message = ""
        self.eog_fast_window = EOG_FAST_WINDOW
        self.eog_fast_interval = EOG_FAST_INTERVAL
        self.eog_complete_timeout = EOG_COMPLETE_TIMEOUT
        self.eog_slow_interval = EOG_SLOW_INTERVAL
        # 本地对局历史(结算后留存, 供回溯浏览与"从历史拉黑")
        # 文件名跟随数据文件名: blacklist.json → blacklist_history.json
        try:
            from .history import History
            hist_path = Path(repo.path).parent / f"{Path(repo.path).stem}_history.json"
            self.history = History(hist_path)
        except Exception:
            self.history = None

        self._phase: Optional[str] = None
        self._connected = False
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._backfilled = False           # 首次连上客户端后自动补录一次历史(只做一次)
        self.backfill_max = 20             # 补录时最多回看多少局(客户端本地缓存实测只有几局)
        self._last_lcu_log = 0.0           # 连接失败日志的节流时间戳
        self._rechecking = False           # 是否已有一次"黑名单变更后重查"在跑
        self._recheck_pending = False      # 重查期间又来了变更 -> 跑完再补一次

    # ------------------------------------------------------------- 生命周期
    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, name="lcu-watcher", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _log(self, msg: str) -> None:
        if self.debug:
            print(f"[engine] {msg}")
        applog.write("engine", msg)

    def _log_lcu_error(self, exc: Exception) -> None:
        """连接失败要留痕(30 秒最多一条)。

        为什么必须有: `_discover()` 失败以前是**完全静默**的 —— 客户端某次更新改了
        命令行参数结构之后, 整个工具连不上客户端却一个字都不写, 表现只是"什么都不发生",
        藏了好几天。宁可日志吵一点, 也不要静默瘫痪。
        """
        now = time.time()
        if now - self._last_lcu_log < 30:
            return
        self._last_lcu_log = now
        self._log(f"LCU 不可用: {exc}")
        applog.write("engine", f"当前连接状态: {self.lcu_status()}")

    def lcu_status(self) -> str:
        """给界面/诊断用的连接描述(含凭据来源), 例如 `https://127.0.0.1:5854 [命令行]`。"""
        try:
            return self.lcu.describe()
        except Exception:
            return "?"

    def request_recheck(self) -> bool:
        """黑名单变更后, **立刻**重查本局队友(选人阶段才需要)。

        为什么需要: 拉黑/删黑名单以前只推一个事件刷新黑名单表, 队友面板**不会重查**,
        于是面板会一直显示旧结果 —— 明明刚把某个队友拉黑了, 那一行还写着"安全",
        要等到下一次阶段变化才更新(用户看到的就是"刷新后绿变红")。

        非阻塞: 重查会拉 LCU 会话并做并发名反查, 不能卡住 HTTP 请求, 所以放后台线程。
        去重: 同一时刻只跑一个; 期间又来的变更记成 pending, 跑完自动补一次。
        """
        if self._phase != "ChampSelect":
            return False
        self._recheck_pending = True
        if self._rechecking:
            return True
        self._rechecking = True

        def worker() -> None:
            try:
                while self._recheck_pending and not self._stop.is_set():
                    self._recheck_pending = False
                    try:
                        self._on_champ_select()
                    except Exception as exc:
                        self._log(f"黑名单变更后重查失败: {exc}")
            finally:
                self._rechecking = False

        threading.Thread(target=worker, daemon=True, name="recheck").start()
        return True

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.poll_once()
                time.sleep(POLL_INTERVAL)
            except LCUError as exc:
                self._set_connected(False)
                self._log_lcu_error(exc)
                time.sleep(DOWN_INTERVAL)
            except Exception as exc:  # 单次轮询异常不应杀死线程
                self._log(f"poll error: {exc}")
                time.sleep(DOWN_INTERVAL)

    def _set_connected(self, ok: bool) -> None:
        if ok != self._connected:
            self._connected = ok
            self.app.set_status("已连接客户端" if ok else "未检测到客户端, 等待启动...")
            if not ok:
                self._phase = None
            elif not self._backfilled:
                # 首次连上客户端时补录一次: 把"程序没在运行时打的局"从客户端本地历史补进来。
                # 放后台线程, 免得拉明细(最多 10 次请求)拖慢阶段轮询。
                self._backfilled = True
                threading.Thread(target=self._auto_backfill, daemon=True,
                                 name="history-backfill").start()

    def _auto_backfill(self) -> None:
        """启动后的自动补录(静默: 只有真的补到了才提示)。"""
        try:
            time.sleep(2.0)          # 先让主流程把状态/阶段拉起来
            res = self.backfill_history(self.backfill_max)
            if res.get("added"):
                self._log(f"历史补录: 补充 {res['added']} 局(检查 {res['checked']} 局)")
                self.app.notify("历史已补全",
                                f"补录了 {res['added']} 局(程序未运行时的对局)")
            else:
                self._log(f"历史补录: 无新增(检查 {res['checked']} 局, {res.get('message') or ''})")
        except Exception as exc:
            self._log(f"历史补录失败: {exc}")

    # ------------------------------------------------------------- 轮询
    def poll_once(self) -> None:
        phase = self.lcu.get("/lol-gameflow/v1/gameflow-phase")
        self._set_connected(True)
        if phase != self._phase:
            old, self._phase = self._phase, phase
            self._log(f"phase: {old!r} -> {phase!r}")
            on_phase = getattr(self.app, "on_phase", None)
            if on_phase:
                on_phase(phase)
            if phase == "ChampSelect":
                self._on_champ_select()
            elif phase in EOG_TRIGGER_PHASES:
                # PreEndOfGame 就已是"结算界面", 此处立即开始抓取(后台线程, 不阻塞)
                self._on_end_of_game()

    def _ensure_me(self) -> Optional[Identity]:
        """自己身份缺失时(如客户端中途才启动), 从 current-summoner 补一次。"""
        if self.me is None:
            try:
                data = self.lcu.get("/lol-summoner/v1/current-summoner")
                if isinstance(data, dict):
                    self.me = identity_from(data)
            except Exception:
                pass
        return self.me

    # ------------------------------------------------------------- 选人阶段
    def _on_champ_select(self) -> None:
        """进入选人后检查本队队友。

        加固点(进选人瞬间 session 可能尚未填充):
        1. 等待 session 就绪(最多 SESSION_WAIT_SECONDS, 连续 404 视为已离开选人);
        2. 就绪后延迟再读一次并合并, 补全瞬时缺失字段;
        3. 缺名队友并发反查(避免串行超时拖慢);
        4. 同一局内命中次数只 +1 一次(复查/重试不重复计数);
        5. 无论有无命中, 都推送逐队友明细给 UI。
        """
        self._ensure_me()
        notify = getattr(self.app, "on_champ_checking", None)

        if notify:
            notify(me_name=self._me_name(), step="正在读取队友名单…")
        session = self._wait_ready_session(notify)
        if not session:
            self._log("选人 session 未就绪, 本局跳过检查")
            if notify:
                notify(me_name=self._me_name(), step="未读到队友信息(可能已离开选人)")
            return

        members_all = session.get("myTeam") or []
        # 用 gameId 区分"新一局": 同局内的重试/复查共用去重集合, 不重复计数
        key = session.get("gameId") or session.get("id")
        if not key:
            key = "pick:" + ",".join(sorted(
                str(m.get("puuid") or m.get("cellId")) for m in members_all))
        if key != self._check_key:
            self._check_key = key
            self._counted.clear()
            self.roster.clear()

        if self.debug:
            sample = members_all[0] if members_all else {}
            self._log("session.myTeam[0] = " + json.dumps(sample, ensure_ascii=False, default=str))

        local_cell = session.get("localPlayerCellId")
        for m in members_all:
            if m.get("cellId") == local_cell:
                ident = identity_from(m)
                self.me = self.me.merge(ident) if self.me else ident
                self.roster.remember(self.me)
        mate_entries = [(m, identity_from(m)) for m in members_all if m.get("cellId") != local_cell]
        mate_entries = self._resolve_missing_names(mate_entries)

        # 记录我方名单快照(结算接口异常时兜底用, 保证至少能拉黑本队)
        resolved_map = {m.get("cellId"): ident for m, ident in mate_entries}
        snapshot: list[dict] = []
        for m in members_all:
            cell = m.get("cellId")
            ident = self.me if cell == local_cell else (resolved_map.get(cell) or identity_from(m))
            snapshot.append({
                "name": (ident.name if ident else None) or "未知玩家",
                "position": POSITION_ZH.get(m.get("assignedPosition") or "", ""),
                "puuid": ident.puuid if ident else None,
                "summoner_id": ident.summoner_id if ident else None,
                "is_me": cell == local_cell,
            })
        if snapshot:
            self._team_snapshot = snapshot
            # 采集端需要稳定身份供服务端匹配，旧版 Web 仍只接收原来的展示数据。
            on_snapshot = getattr(self.app, "on_team_snapshot", None)
            if on_snapshot and self._phase == "ChampSelect":
                on_snapshot(session.get("gameId") or session.get("id"), snapshot)

        mates: list[dict] = []
        matched_rows: list[dict] = []
        checked = 0
        for member, ident in mate_entries:
            position = POSITION_ZH.get(member.get("assignedPosition") or "", "")
            if not ident.has_id and not ident.name:
                mates.append({"name": "未知玩家", "position": position,
                              "state": "unknown", "hit_count": 0, "notes": ""})
                continue
            checked += 1
            self.roster.remember(ident)
            hit = self.repo.find_by_identity(ident.puuid, ident.summoner_id, ident.name)
            row = None
            if hit:
                if hit["id"] not in self._counted:   # 同一局只计一次
                    self.repo.register_hit(hit["id"])
                    self._counted.add(hit["id"])
                row = self.repo.get(hit["id"]) or hit
                matched_rows.append(row)
            mates.append({
                "name": ident.name or "未知玩家",
                "position": position,
                "state": "hit" if row else "safe",
                "hit_count": int((row or {}).get("hit_count") or 0),
                "notes": (row or {}).get("notes") or "",
            })

        if matched_rows:
            names = ", ".join(str(r.get("display_name") or "?") for r in matched_rows)
            self._log(f"黑名单命中 {len(matched_rows)} 人: {names}")

        checker = getattr(self.app, "on_champ_check", None)
        if checker is not None:
            checker(me_name=self._me_name(), hits=matched_rows, checked=checked,
                    total=len(mate_entries), teammates=mates)
        elif matched_rows:
            names = ", ".join(str(r.get("display_name") or "?") for r in matched_rows)
            self.app.show_hit(matched_rows, me_name=self._me_name())
            self.app.notify("发现黑名单队友", f"本局队友: {names}")

    def _wait_ready_session(self, notify=None) -> Optional[dict]:
        """等待选人 session 就绪, 再做一次二次读取合并(进选人瞬间字段可能不全)。"""
        wait = getattr(self, "session_wait_seconds", SESSION_WAIT_SECONDS)
        recheck = getattr(self, "session_recheck_delay", SESSION_RECHECK_DELAY)
        deadline = time.time() + wait
        misses = 0
        session = None
        while time.time() < deadline and not self._stop.is_set():
            try:
                s = self.lcu.get("/lol-champ-select/v1/session")
            except LCUError:
                s = None
            if isinstance(s, dict) and s.get("myTeam") and self._has_local(s):
                session = s
                break
            if s is None:
                misses += 1
                if misses >= SESSION_MISS_LIMIT:   # 连续 404 → 大概率已离开选人
                    return None
            elif notify:
                notify(me_name=self._me_name(), step="正在等待队友信息…")
            time.sleep(1.0)

        if not session:
            return None
        if recheck > 0:
            if notify:
                notify(me_name=self._me_name(), step="正在核对队友信息…")
            time.sleep(recheck)
            try:
                s2 = self.lcu.get("/lol-champ-select/v1/session")
                if isinstance(s2, dict) and s2.get("myTeam"):
                    session = self._merge_sessions(session, s2)
            except LCUError:
                pass
        return session

    @staticmethod
    def _has_local(session: dict) -> bool:
        cell = session.get("localPlayerCellId")
        return any(m.get("cellId") == cell for m in (session.get("myTeam") or []))

    @staticmethod
    def _merge_sessions(a: dict, b: dict) -> dict:
        """两次读取取成员更全的一份, 并逐成员补缺字段。"""
        ma = {m.get("cellId"): m for m in (a.get("myTeam") or [])}
        mb = {m.get("cellId"): m for m in (b.get("myTeam") or [])}
        merged = []
        for cell in list(ma) + [c for c in mb if c not in ma]:
            m1, m2 = ma.get(cell) or {}, mb.get(cell) or {}
            out = dict(m1)
            for k, v in m2.items():
                if out.get(k) in (None, "", 0) and v not in (None, "", 0):
                    out[k] = v
            merged.append(out)
        best = b if len(mb) >= len(ma) else a
        result = dict(best)
        result["myTeam"] = merged
        return result

    def _resolve_missing_names(self, entries: list) -> list:
        """缺名队友并发反查(串行逐个超时会明显拖慢选人加载)。"""
        todo = [(m, i) for m, i in entries if not i.name and i.summoner_id]
        if not todo:
            return entries
        try:
            with ThreadPoolExecutor(max_workers=min(4, len(todo))) as pool:
                resolved = list(pool.map(lambda t: self._resolve_name(t[1]), todo))
        except Exception:
            return entries
        mapping = {id(ident): new for (_, ident), new in zip(todo, resolved)}
        return [(m, mapping.get(id(ident), ident)) for m, ident in entries]

    def _resolve_name(self, ident: Identity) -> Identity:
        try:
            data = self.lcu.get(f"/lol-summoner/v1/summoners/{ident.summoner_id}",
                                timeout=NAME_RESOLVE_TIMEOUT)
            if isinstance(data, dict):
                got = identity_from(data)
                return ident.merge(got)
        except Exception:
            pass
        return ident

    def _me_name(self) -> str:
        return self.me.name if self.me and self.me.name else "我"

    # ------------------------------------------------------------- 结算阶段
    def _on_end_of_game(self) -> None:
        """结算数据抓取入口: 异步(默认)或同步(自测)。

        国服 PreEndOfGame 就已是结算界面, 而 eog 接口此时可能还是 404,
        所以抓取放到后台线程持续重试, 绝不阻塞阶段轮询。
        """
        if not getattr(self, "eog_async", True):
            self._eog_fetch_loop()
            return
        if self._eog_thread is not None and self._eog_thread.is_alive():
            return  # 同一结算期已在抓, 不重复启动
        self._eog_thread = threading.Thread(target=self._eog_fetch_loop,
                                           name="eog-fetch", daemon=True)
        self._eog_thread.start()

    def _eog_status(self, state: str, message: str = "") -> None:
        self.eog_state = state
        self.eog_message = message
        self._log(f"eog-status: {state} {message}")
        cb = getattr(self.app, "on_eog_status", None)
        if cb is not None:
            cb(state=state, message=message)

    def _try_complete_eog(self) -> bool:
        """尝试获取并发布完整结算名单; 任何异常都被吞掉并记日志(线程绝不能死)。"""
        try:
            block = self.lcu.get("/lol-end-of-game/v1/eog-stats-block",
                                 timeout=EOG_HTTP_TIMEOUT)
        except LCUError as exc:
            self._log(f"eog 暂不可用: {exc}")
            return False
        except Exception as exc:
            self._log(f"eog 请求异常: {exc}")
            return False
        if not isinstance(block, dict):
            return False
        try:
            players, my_win = self._players_from_eog(block)
        except Exception as exc:
            self._log(f"结算数据解析失败(已跳过本次): {exc}")
            self._log(traceback.format_exc())
            return False
        if not players:
            return False
        mode = block.get("queueType") or block.get("gameMode")
        self._publish_eog(block.get("gameId"), players, my_win, mode=mode, source="eog")
        self._eog_status("complete", "结算名单已就绪")
        return True

    def _best_effort_players(self):
        """兜底: 战绩明细 → 选人快照。返回 (players, my_win, game_id, 来源说明)。"""
        try:
            players, my_win, gid = self._fallback_from_history()
        except Exception as exc:
            self._log(f"战绩明细兜底失败: {exc}")
            players = []
        if players:
            return players, my_win, gid, "战绩明细"
        try:
            snap = self._fallback_from_snapshot()
        except Exception as exc:
            self._log(f"选人快照兜底失败: {exc}")
            snap = []
        if snap:
            return snap, None, None, "选人名单(仅本队)"
        return [], None, None, ""

    def _eog_fetch_loop(self) -> None:
        """结算抓取: 先快速争取完整名单; 超时则先给兜底(用户立刻可用), 后台继续补齐。

        设计要点:
        - 全流程异常保护 —— 过去解析异常会让线程静默死掉, 表现就是"卡在正在获取";
        - "先兜底后补齐" —— 不让用户干等 1 分钟;
        - 每一步都写 logs/app.log, 卡住后可直接查现场。
        """
        try:
            self._ensure_me()
            self._eog_status("fetching", "正在获取结算数据…")
            self._log(f"开始抓取结算数据 (阶段={self._phase}, 异步={self.eog_async})")

            # 阶段一: 快速窗口内先争取完整名单
            fast_deadline = time.time() + self.eog_fast_window
            while time.time() < fast_deadline and not self._stop.is_set():
                if self._try_complete_eog():
                    return
                time.sleep(self.eog_fast_interval)

            # 阶段二: 先给可用兜底, 用户不必等
            players, my_win, gid, source = self._best_effort_players()
            if players:
                self._eog_status("fallback", f"已用{source}先出名单, 正在补齐完整数据…")
                self._publish_eog(gid, players, my_win,
                                  source="snapshot" if "快照" in source or "选人" in source else "history")

            # 阶段三: 后台继续补齐(拿到完整名单会覆盖刷新)
            deadline = time.time() + self.eog_complete_timeout
            while time.time() < deadline and not self._stop.is_set():
                if self._try_complete_eog():
                    if players:
                        self._eog_status("complete", "已补齐完整结算名单(10 人)")
                    return
                time.sleep(self.eog_slow_interval)

            if players:
                self._eog_status("fallback", f"仅获取到{source}; 完整结算数据未取到")
            else:
                self._log("结算数据获取失败(接口无响应或超时)")
                self._eog_status("failed", "结算数据获取失败, 可跑 --diag 查看日志")
                self.app.notify("结算数据获取失败", "接口无响应; 可跑 --diag 查看日志")
        except Exception as exc:  # 兜底: 线程绝不允许静默死亡
            self._log(f"结算抓取线程异常: {exc}")
            self._log(traceback.format_exc())
            self._eog_status("failed", f"结算抓取异常: {exc}")

    def _publish_eog(self, game_id, players: list[dict], my_win,
                     mode=None, source: str = "eog") -> None:
        self.last_game = {"players": players, "game_id": game_id, "my_win": my_win}
        self._log(f"发布结算名单: {len(players)} 人 gameId={game_id} my_win={my_win} 来源={source}")
        # 留存本局到本地历史(供之后回溯浏览/拉黑)
        if self.history is not None:
            try:
                self.history.add_game(game_id=game_id, mode=mode, my_win=my_win,
                                      players=players, source=source)
            except Exception as exc:
                self._log(f"写入对局历史失败: {exc}")
        self.app.show_eog(players, game_id=game_id, my_win=my_win)
        self.app.notify("本局结束", "结算名单已生成, 可在面板一键拉黑")

    def _fallback_from_history(self):
        """兜底 1: 用自己最近一局的对局明细组装名单(失败返回 ([], None, None))。"""
        me = self._ensure_me()
        if not (me and me.puuid):
            return [], None, None
        # 注意: 明细走 /v1/games/{id}; 老的 .../products/lol/{puuid}/matches/{id} 实测 404
        gid = matchhistory.latest_game_id(self.lcu, me.puuid, timeout=EOG_HTTP_TIMEOUT)
        detail = matchhistory.get_detail(self.lcu, gid, timeout=EOG_HTTP_TIMEOUT)
        if not detail:
            return [], None, None

        players, my_win = matchhistory.parse_players(
            detail,
            lookup=self.roster.lookup,
            is_me=lambda ident: self._is_me(ident, me),
            champion_name=self.gamedata.champion_name,
            blacklist_lookup=lambda p: self.repo.find_by_identity(
                p["puuid"], p["summoner_id"],
                None if (p["puuid"] or p["summoner_id"]) else p["name"]),
        )
        if not players:
            return [], None, None
        return players, my_win, gid

    # ------------------------------------------------------------- 历史补录
    def _known_game_ids(self) -> set:
        """本地历史里已有的 gameId（补录时用来跳过）。"""
        try:
            return {g.get("game_id") for g in (self.history.games() if self.history else [])}
        except Exception:
            return set()

    def backfill_history(self, max_games: int = 20) -> dict:
        """把"程序没在运行时打的局"从客户端本地历史补录进来。

        背景: 程序只在运行中才记录对局, 关着程序打的那几局不会自己出现。
        做法: 列表拿 gameId/时间/胜负 → 对本地缺的逐个取明细(完整 10 人) → 写入历史。
              时间用对局真实开始时间, 不记成"现在"。
        任何失败都降级为统计返回, 不抛异常。
        """
        empty = {"ok": False, "checked": 0, "added": 0, "failed": 0, "message": ""}
        if self.history is None:
            return {**empty, "message": "本地历史不可用"}
        me = self._ensure_me()
        if not (me and me.puuid):
            return {**empty, "message": "还没拿到自己的身份（等客户端连上再试）"}

        try:
            items = matchhistory.list_recent(self.lcu, me.puuid, count=max_games)
        except Exception as exc:
            return {**empty, "message": f"读取失败: {exc}"}
        if not items:
            return {**empty, "message": "客户端没返回对局历史"}

        known = self._known_game_ids()
        added = failed = 0
        for it in items:
            gid = it.get("gameId")
            if not gid or gid in known:
                continue
            detail = matchhistory.get_detail(self.lcu, gid)
            if not detail:
                failed += 1
                continue
            players, my_win = matchhistory.parse_players(
                detail,
                lookup=self.roster.lookup,
                is_me=lambda ident: self._is_me(ident, me),
                champion_name=self.gamedata.champion_name,
                blacklist_lookup=lambda p: self.repo.find_by_identity(
                    p["puuid"], p["summoner_id"],
                    None if (p["puuid"] or p["summoner_id"]) else p["name"]),
            )
            if not players:
                failed += 1
                continue
            try:
                self.history.add_game(
                    game_id=gid, mode=matchhistory.game_mode(detail), my_win=my_win,
                    players=players, source="backfill",
                    ts=matchhistory.game_time(detail))
                added += 1
            except Exception as exc:
                self._log(f"补录写入失败 gameId={gid}: {exc}")
                failed += 1

        msg = f"检查 {len(items)} 局"
        if added:
            msg += f"，补录 {added} 局"
        if failed:
            msg += f"，{failed} 局取明细失败"
        if not added and not failed:
            msg += "，没有缺的（已是最新）"
        return {"ok": True, "checked": len(items), "added": added,
                "failed": failed, "message": msg}

    def _fallback_from_snapshot(self) -> list[dict]:
        """兜底 2: 用选人阶段记录的我方名单(始终可用, 保证至少能拉黑本队)。"""
        out: list[dict] = []
        for s in self._team_snapshot or []:
            hit = self.repo.find_by_identity(s.get("puuid"), s.get("summoner_id"), None)
            out.append({
                "name": s.get("name") or "?",
                "champion": "-", "kda": "-",
                "team_id": None, "win": None,
                "is_me_team": True, "is_me": bool(s.get("is_me")),
                "puuid": s.get("puuid"), "summoner_id": s.get("summoner_id"),
                "blacklisted": bool(hit),
                "blacklist_id": hit["id"] if hit else None,
                "notes": (hit or {}).get("notes") or "",
            })
        return out

    def _players_from_eog(self, block: dict) -> tuple[list[dict], Optional[bool]]:
        """把 eog-stats-block 组装为 10 人清单(兼容 国服players / 外服participants)。

        返回 (players, my_win)。players 每项字段与 Web/演示 UI 兼容。
        """
        # 脏数据防御: teams/players 里混入 None 或非字典时直接过滤, 不让解析炸掉
        teams = [t for t in (block.get("teams") or []) if isinstance(t, dict)]
        me = self._ensure_me()

        def members_of(team: dict) -> list[dict]:
            """兼容 国服 players / 外服 participants; 两套字段并存时合并去重,
            避免其中一个存在但为空/脏时遮蔽另一个的有效数据。"""
            raw: list = []
            for key in ("players", "participants"):
                v = team.get(key)
                if isinstance(v, list):
                    raw.extend(v)
            seen, out = set(), []
            for m in raw:
                if not isinstance(m, dict):
                    continue
                mk = (m.get("cellId"), m.get("summonerId"), m.get("puuid"), m.get("summonerName"))
                if mk in seen:
                    continue
                seen.add(mk)
                out.append(m)
            return out

        # 第一遍: 定位我方队伍与胜负(isLocalPlayer 或身份匹配)
        my_team_id: Optional[int] = None
        my_win: Optional[bool] = None
        for team in teams:
            tid = team.get("teamId")
            w = team.get("isWinningTeam")
            if w is None:
                w = team.get("win")
            for m in members_of(team):
                if bool(m.get("isLocalPlayer")) or self._is_me(identity_from(m), me):
                    my_team_id = tid
                    if w is None:
                        st = m.get("stats") if isinstance(m.get("stats"), dict) else {}
                        if st.get("WIN") is not None:
                            w = bool(st.get("WIN"))
                        elif st.get("win") is not None:
                            w = bool(st.get("win"))
                    my_win = bool(w) if w is not None else None
                    break
            if my_team_id is not None:
                break

        # 第二遍: 组装全部玩家
        out: list[dict] = []
        for team in teams:
            tid = team.get("teamId")
            team_win = team.get("isWinningTeam")
            if team_win is None:
                team_win = team.get("win")
            members = members_of(team)
            for m in members:
                ident = self.roster.lookup(identity_from(m))
                if not ident.has_id and not ident.name:
                    continue  # 无法识别(系统占位等)
                stats = m.get("stats") if isinstance(m.get("stats"), dict) else {}
                kills = _u(stats, "CHAMPIONS_KILLED", "kills")
                deaths = _u(stats, "NUM_DEATHS", "deaths")
                assists = _u(stats, "ASSISTS", "assists")

                is_me = bool(m.get("isLocalPlayer")) or self._is_me(ident, me)
                if is_me:
                    self.me = (self.me or Identity()).merge(ident)  # 名字补全(riotIdGameName)

                is_my_side = (is_me or (my_team_id is not None and tid == my_team_id)
                              or bool(team.get("isPlayerTeam")))
                if my_win is None and is_my_side and team_win is not None:
                    my_win = bool(team_win)

                hit = self.repo.find_by_identity(
                    ident.puuid, ident.summoner_id,
                    ident.name if not ident.has_id else None)
                out.append({
                    "name": ident.name or m.get("summonerName") or "?",
                    "champion": m.get("championName") or self.gamedata.champion_name(m.get("championId")),
                    "kda": f"{kills} / {deaths} / {assists}",
                    "team_id": tid,
                    "win": bool(team_win) if team_win is not None else None,
                    "is_me_team": is_my_side,
                    "is_me": is_me,
                    "puuid": ident.puuid,
                    "summoner_id": ident.summoner_id,
                    "blacklisted": bool(hit),
                    "blacklist_id": hit["id"] if hit else None,
                    "notes": (hit or {}).get("notes") or "",
                })
        return out, my_win

    def _is_me(self, ident: Identity, me: Optional[Identity]) -> bool:
        if not me:
            return False
        if me.summoner_id and ident.summoner_id == me.summoner_id:
            return True
        if me.puuid and ident.puuid == me.puuid:
            return True
        if me.name and ident.name:
            return me.name.casefold() == ident.name.casefold()
        return False

    # ------------------------------------------------------------- 只读快照(供 Web 面板)
    @property
    def phase(self) -> Optional[str]:
        return self._phase

    @property
    def connected(self) -> bool:
        return self._connected

    @property
    def me_name(self) -> str:
        return self._me_name()

    @property
    def last_game_data(self) -> Optional[dict]:
        return self.last_game if self.last_game else None
