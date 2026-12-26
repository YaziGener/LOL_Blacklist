"""本地黑名单 JSON 存储(替代早期 SQLite 实现)。

背景: SQLite 文件跑在 E 盘外置移动硬盘上偶发 unable to open database file;
改用单文件 JSON —— 人可读、易备份、对移动盘友好(原子替换写, 不依赖 WAL/锁文件)。

设计:
- 文件结构 {"next_id": int, "items": [{行dict}, ...]}, items 按 id 升序;
- 模块级 RLock 保证单进程多线程(引擎/Web/旧 UI)读写安全;
- 写盘原子化: 先写 <file>.tmp 再 os.replace;
- 文件损坏时改名 <file>.bad 以空库启动, 不崩;
- 首次启动如旧 SQLite blacklist.db 存在则自动导入一次(成功后保留 db 供手动删除)。

公开方法(add/delete/update_notes/register_hit/find_by_identity/get/all/count)与
返回的行字段(id/puuid/summoner_id/display_name/tagline/notes/created_at/
last_seen_at/hit_count)保持与旧实现一致, 调用方无需改动。
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

_LOCK = threading.RLock()
_FIELDS = ("id", "puuid", "summoner_id", "display_name", "tagline",
           "notes", "created_at", "last_seen_at", "hit_count")

# 批量录入: 先按行处理(便于识别行首序号), 再在行内按分隔符拆分, 最后识别 ID 形态
_LINE_SPLIT_RE = re.compile(r"[\n\r]+")
_INLINE_SPLIT_RE = re.compile(r"[,，;；、\t]+")
_UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
                      r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
# 行首序号(从 Excel/记事本复制常见): "1. " / "12、" / "3)" / "5："
_SEQ_RE = re.compile(r"^\s*\d{1,3}\s*[.、)）:：]\s*")


def _iter_bulk_tokens(text: str):
    """按行去序号 → 行内按分隔符拆分, 顺序产出待解析片段。

    这样 `2、李四`(顿号作序号) 与 `张三、李四`(顿号作列表分隔) 都不会被切错。
    """
    for line in _LINE_SPLIT_RE.split((text or "").lstrip("\ufeff")):
        line = _SEQ_RE.sub("", (line or "").strip())
        for raw in _INLINE_SPLIT_RE.split(line):
            yield raw


def parse_bulk_ids(text: str, limit: int = 500) -> list[dict]:
    """把粘贴的多行文本解析成待拉黑条目(供"手动批量添加")。

    支持形态:
      - 名字(如 `张三`)
      - 名字#TAG(如 `张三#1234` → display_name + tagline)
      - puuid(8-4-4-4-12)
      - 纯数字(视为 summonerId)
    分隔: 换行 / 英文逗号 / 中文逗号 / 分号 / 顿号 / Tab; 自动去空白、去重(保序)。
    返回 [{raw, name, tagline, puuid, summoner_id}]
    """
    out: list[dict] = []
    seen: set[str] = set()
    for raw in _iter_bulk_tokens(text):
        item = (raw or "").strip().strip('"').strip("'").strip()
        if not item:
            continue
        key = item.casefold()
        if key in seen:
            continue
        seen.add(key)
        entry = {"raw": item, "name": None, "tagline": None,
                 "puuid": None, "summoner_id": None}
        if _UUID_RE.match(item):
            entry["puuid"] = item
        elif "#" in item:
            name, _, tag = item.partition("#")
            entry["name"] = name.strip() or None
            entry["tagline"] = tag.strip() or None
            if not entry["name"]:
                continue
        elif item.isdigit():
            entry["summoner_id"] = int(item)
        else:
            entry["name"] = item
        out.append(entry)
        if len(out) >= max(1, limit):
            break
    return out


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _legacy_rows(db_file: Path) -> Optional[list[dict]]:
    """尝试从旧 SQLite 库读全部黑名单行(用于一次性自动迁移)。失败返回 None。"""
    try:
        conn = sqlite3.connect(f"file:{db_file}?mode=ro", uri=True, timeout=5)
        try:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT id,puuid,summoner_id,display_name,tagline,notes,"
                "created_at,last_seen_at,hit_count FROM blacklist ORDER BY id"
            ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                out.append({k: d.get(k) for k in _FIELDS})
            return out
        finally:
            conn.close()
    except Exception:
        return None


class Blacklist:
    def __init__(self, db_path: str | Path):
        self.path = Path(db_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._data = self._load()

    # ------------------------------------------------------------------ 读写底层
    def _load(self) -> dict:
        if self.path.exists():
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(data, dict) and isinstance(data.get("items"), list):
                    self._normalize(data)
                    return data
                raise ValueError("结构不正确")
            except Exception:
                bad = Path(str(self.path) + ".bad")
                try:
                    if not bad.exists():
                        os.replace(self.path, bad)
                    print(f"[警告] 黑名单文件损坏, 已备份为 {bad.name}, 以空库启动")
                except OSError:
                    pass
        # 旧 SQLite 数据一次性自动导入
        legacy = self.path.parent / "blacklist.db"
        if legacy.exists():
            rows = _legacy_rows(legacy)
            if rows is not None:
                next_id = max([int(r["id"] or 0) for r in rows] + [0]) + 1
                data = {"next_id": next_id, "items": rows}
                self._write(data)
                print(f"[提示] 已把旧 SQLite 数据({len(rows)} 条)导入 {self.path.name}；"
                      f"确认无误后可手动删除 {legacy.name}")
                return data
            print("[警告] 检测到旧 blacklist.db 但读取失败, 请手动处理该文件")
        return {"next_id": 1, "items": []}

    @staticmethod
    def _normalize(data: dict) -> None:
        seen = {int(r["id"]) for r in data["items"] if isinstance(r.get("id"), int)}
        nxt = int(data.get("next_id") or 1)
        if nxt <= (max(seen) if seen else 0):
            data["next_id"] = (max(seen) if seen else 0) + 1
        # 补缺省字段, 兼容手改/旧版本文件
        for r in data["items"]:
            for k in _FIELDS:
                if k not in r:
                    r[k] = None if k != "notes" else ""
            if r.get("hit_count") is None:
                r["hit_count"] = 0

    def _write(self, data: Optional[dict] = None) -> None:
        payload = data if data is not None else self._data
        tmp = Path(str(self.path) + ".tmp")
        try:
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                           encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError as exc:
            print(f"[错误] 黑名单写入失败({exc})。若为磁盘掉线/只读, 请重启程序, "
                  f"将自动改用 %APPDATA%\\LOLBlacklist 目录")
            raise

    def _find_index(self, entry_id: int) -> Optional[int]:
        for i, r in enumerate(self._data["items"]):
            if r["id"] == entry_id:
                return i
        return None

    def switch_to(self, path: str | Path) -> int:
        """运行时切换数据文件并重新加载(不复制数据), 返回条目数。

        供界面「设置」里更改存储目录使用; 数据迁移(拷贝)由调用方先完成。
        就地改 self.path/self._data, 因为引擎与 Web 层共享同一个实例。
        """
        with _LOCK:
            self.path = Path(path)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._data = self._load()
            return len(self._data.get("items") or [])

    # ------------------------------------------------------------------ 写
    def add(self, puuid: str | None = None, summoner_id: int | None = None,
            display_name: str | None = None, tagline: str | None = None,
            notes: str = "") -> dict[str, Any]:
        with _LOCK:
            view = self.find_by_identity(puuid, summoner_id, display_name)
            if view:
                # 注意: find_by_identity 返回的是副本, 必须回到真实数据上改, 否则写盘写的是旧值
                idx = self._find_index(view["id"])
                if idx is not None:
                    row = self._data["items"][idx]
                    upd = False
                    if display_name and not row.get("display_name"):
                        row["display_name"] = display_name
                        upd = True
                    if tagline and not row.get("tagline"):
                        row["tagline"] = tagline
                        upd = True
                    old_notes = row.get("notes") or ""
                    if notes and notes not in old_notes:
                        merged = old_notes.strip("; ")
                        row["notes"] = f"{merged}; {notes}".strip("; ") if merged else notes
                        upd = True
                    if upd:
                        self._write()
                    return dict(row)
            row = {
                "id": self._data["next_id"],
                "puuid": puuid or None,
                "summoner_id": summoner_id or None,
                "display_name": display_name or None,
                "tagline": tagline or None,
                "notes": notes or "",
                "created_at": _now(),
                "last_seen_at": None,
                "hit_count": 0,
            }
            self._data["next_id"] += 1
            self._data["items"].append(row)
            self._write()
            return dict(row)

    def add_many(self, entries: list[dict], notes: str = "") -> dict[str, list]:
        """批量加入黑名单(手动录入用)。返回 {added, updated, failed}。

        added/updated 为写入后的行; 已存在(同 puuid/sid/名字)视为更新(合并备注)。
        """
        added: list[dict] = []
        updated: list[dict] = []
        failed: list[dict] = []
        for entry in entries or []:
            e = entry if isinstance(entry, dict) else {}
            try:
                existed = self.find_by_identity(e.get("puuid"), e.get("summoner_id"),
                                                e.get("name"))
                row = self.add(puuid=e.get("puuid"), summoner_id=e.get("summoner_id"),
                               display_name=e.get("name"), tagline=e.get("tagline"),
                               notes=notes)
                (updated if existed else added).append(row)
            except Exception as exc:
                failed.append({"raw": e.get("raw"), "error": str(exc)})
        return {"added": added, "updated": updated, "failed": failed}

    def delete(self, entry_id: int) -> None:
        with _LOCK:
            idx = self._find_index(entry_id)
            if idx is None:
                return
            self._data["items"].pop(idx)
            self._write()

    def update_notes(self, entry_id: int, notes: str) -> None:
        with _LOCK:
            idx = self._find_index(entry_id)
            if idx is None:
                return
            self._data["items"][idx]["notes"] = notes
            self._write()

    def register_hit(self, entry_id: int) -> None:
        """命中一次: hit_count +1, 更新 last_seen_at。"""
        with _LOCK:
            idx = self._find_index(entry_id)
            if idx is None:
                return
            row = self._data["items"][idx]
            row["hit_count"] = int(row.get("hit_count") or 0) + 1
            row["last_seen_at"] = _now()
            self._write()

    # ------------------------------------------------------------------ 读
    def get(self, entry_id: int) -> Optional[dict[str, Any]]:
        with _LOCK:
            idx = self._find_index(entry_id)
            return dict(self._data["items"][idx]) if idx is not None else None

    def find_by_identity(self, puuid: str | None = None,
                         summoner_id: int | None = None,
                         display_name: str | None = None) -> Optional[dict[str, Any]]:
        """三级匹配: puuid > summoner_id > display_name(忽略大小写)。"""
        with _LOCK:
            items = self._data["items"]
            if puuid:
                for r in items:
                    if r.get("puuid") == puuid:
                        return dict(r)
            if summoner_id:
                sid = int(summoner_id)
                for r in items:
                    if r.get("summoner_id") == sid:
                        return dict(r)
            if display_name:
                low = display_name.casefold()
                for r in items:
                    if (r.get("display_name") or "").casefold() == low:
                        return dict(r)
        return None

    def all(self, keyword: str | None = None) -> list[dict[str, Any]]:
        with _LOCK:
            items = sorted(self._data["items"],
                           key=lambda r: int(r.get("id") or 0), reverse=True)
            if keyword:
                low = keyword.casefold()
                items = [r for r in items
                         if low in (r.get("display_name") or "").casefold()
                         or low in (r.get("notes") or "").casefold()
                         or low in (r.get("puuid") or "").casefold()]
            return [dict(r) for r in items]

    def count(self) -> int:
        with _LOCK:
            return len(self._data["items"])
