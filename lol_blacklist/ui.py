"""tkinter 界面: 隐藏主窗 + 置顶提醒窗 + 结算"一键拉黑"窗 + 黑名单管理窗 + pystray 托盘。

跨线程安全约定:
- 只有主线程可以碰 tkinter;
- 引擎/托盘线程把动作包成闭包扔进 self.q, 主线程每 80ms 排空执行。
"""
from __future__ import annotations

import queue
import threading
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, simpledialog, ttk
from typing import Any, Callable, Optional

try:
    from PIL import Image, ImageDraw, ImageTk
    HAVE_PIL = True
except Exception:  # pragma: no cover
    HAVE_PIL = False

import pystray

from . import paths

FONT = "Microsoft YaHei UI"
AUTO_CLOSE_MS = 60_000  # 结算窗 60 秒无操作自动收起


def load_icon_image() -> Optional[Image.Image]:
    """加载/生成托盘图标(assets/icon.png), 失败返回 None。

    注意: 打包成 exe 后资源可能落在只读的解包目录里, 所以"生成"那一步写到用户目录。
    """
    if not HAVE_PIL:
        return None
    path = paths.resource("assets/icon.png")
    try:
        if path.exists():
            return Image.open(path)
    except Exception:
        pass
    try:
        img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.rounded_rectangle([2, 2, 61, 61], radius=14, fill=(13, 71, 161, 255))
        d.ellipse([12, 8, 52, 48], outline=(255, 255, 255, 255), width=4)
        d.line([19, 15, 45, 41], fill=(224, 32, 32, 255), width=5)
        d.line([45, 15, 19, 41], fill=(224, 32, 32, 255), width=5)
        # 写一份到用户目录, 下次直接可用(项目目录可能只读)
        cache = paths.app_data_dir() / "icon.png"
        cache.parent.mkdir(parents=True, exist_ok=True)
        img.save(cache)
        return img
    except Exception:
        return None


class App:
    """程序主窗口壳: 常驻托盘, 各业务窗口由此弹出。所有公开方法均可跨线程调用。"""

    def __init__(self, repo, *, on_quit: Optional[Callable[[], None]] = None,
                 debug: bool = False):
        self.repo = repo
        self.on_quit = on_quit
        self.debug = debug
        self.q: "queue.Queue[Callable[[], None]]" = queue.Queue()

        self.root = tk.Tk()
        self.root.withdraw()
        self.root.title("LOL 黑名单助手")

        self._icon_img = load_icon_image()
        if self._icon_img is not None:
            try:
                self._tk_photo = ImageTk.PhotoImage(self._icon_img)
                self.root.iconphoto(True, self._tk_photo)
            except Exception:
                self._tk_photo = None

        self._tray: Optional[pystray.Icon] = None
        self._tray_thread: Optional[threading.Thread] = None
        self._hit_win: Optional[tk.Toplevel] = None
        self._eog_win: Optional[tk.Toplevel] = None
        self._manager: Optional[tk.Toplevel] = None
        self._last_eog: Optional[dict] = None
        self._status = "启动中..."

        self._start_tray()
        self.root.after(80, self._drain)

    # ================================================================ 线程桥
    def _post(self, fn: Callable[[], None]) -> None:
        self.q.put(fn)

    def _drain(self) -> None:
        try:
            while True:
                fn = self.q.get_nowait()
                try:
                    fn()
                except Exception as exc:
                    print(f"[ui] {exc}")
        except queue.Empty:
            pass
        self.root.after(80, self._drain)

    def run(self) -> None:
        self.root.mainloop()
        try:
            if self._tray is not None:
                self._tray.stop()
        except Exception:
            pass

    # ================================================================ 托盘
    def _start_tray(self) -> None:
        if self._icon_img is None:
            return
        menu = pystray.Menu(
            pystray.MenuItem("黑名单管理", lambda *_: self._post(self.open_manager)),
            pystray.MenuItem("最近结算名单", lambda *_: self._post(self._reopen_last_eog)),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("退出", self._do_quit),
        )
        self._tray = pystray.Icon(
            "lol_blacklist", self._icon_img, "LOL 黑名单助手", menu)
        self._tray_thread = threading.Thread(target=self._tray.run, daemon=True)
        self._tray_thread.start()

    def _do_quit(self, *_args) -> None:
        def _quit_main():
            if self.on_quit:
                self.on_quit()
            self.root.quit()
        self._post(_quit_main)

    # ================================================================ 对外(线程安全)
    def set_status(self, text: str) -> None:
        self._status = text
        self._post(self._apply_status)

    def notify(self, title: str, message: str) -> None:
        self._post(lambda: self._do_notify(title, message))

    def show_hit(self, rows: list[dict], me_name: str = "我") -> None:
        self._post(lambda: self._open_hit_window(rows, me_name))

    def show_eog(self, players: list[dict], game_id=None, my_win: Optional[bool] = None) -> None:
        self._post(lambda: self._open_eog_window(players, game_id, my_win))

    def open_manager(self) -> None:
        self._post(self._open_manager_window)

    # ================================================================ 内部(主线程)
    def _apply_status(self) -> None:
        if self._tray is not None:
            try:
                self._tray.title = f"LOL 黑名单助手 · {self._status}"
            except Exception:
                pass

    def _do_notify(self, title: str, message: str) -> None:
        if self._tray is not None:
            try:
                self._tray.notify(message, title)
            except Exception:
                pass

    def _place_top_right(self, win: tk.Toplevel) -> None:
        win.update_idletasks()
        w = max(win.winfo_reqwidth(), 360)
        h = win.winfo_reqheight()
        x = win.winfo_screenwidth() - w - 40
        y = 60
        win.geometry(f"{w}x{h}+{x}+{y}")

    def _destroy_win(self, win: Optional[tk.Toplevel]) -> None:
        try:
            if win is not None and win.winfo_exists():
                win.destroy()
        except Exception:
            pass

    # ----------------------------------------------------------- 黑名单命中提醒
    def _open_hit_window(self, rows: list[dict], me_name: str) -> None:
        self._destroy_win(self._hit_win)
        win = tk.Toplevel(self.root)
        self._hit_win = win
        win.title("⚠ 黑名单队友")
        win.attributes("-topmost", True)
        win.resizable(False, False)
        win.configure(bg="#fff8f6")

        ttk.Label(win, text=f"{me_name}, 本局有黑名单队友！",
                  font=(FONT, 12, "bold"), foreground="#b00020",
                  background="#fff8f6").pack(padx=18, pady=(16, 2))
        ttk.Label(win, text="本工具只提醒、不代操作，是否继续请自行判断",
                  font=(FONT, 8), foreground="#999",
                  background="#fff8f6").pack(padx=18)
        for r in rows:
            line = f"  {r.get('display_name') or '?'}   · 命中 {r.get('hit_count')} 次"
            note = r.get("notes")
            if note:
                line += f"   · 备注: {note}"
            ttk.Label(win, text=line, font=(FONT, 10, "bold"),
                      foreground="#d32f2f",
                      background="#fff8f6").pack(anchor="w", padx=22, pady=(8, 0))
        ttk.Button(win, text="知道了", command=lambda: self._destroy_win(win),
                   width=14).pack(pady=(14, 14))
        self._place_top_right(win)
        win.lift()

    # ----------------------------------------------------------- 结算一键拉黑
    def _open_eog_window(self, players: list[dict], game_id, my_win: Optional[bool]) -> None:
        self._last_eog = {"players": players, "game_id": game_id, "my_win": my_win}
        self._destroy_win(self._eog_win)
        win = tk.Toplevel(self.root)
        self._eog_win = win
        win.title("本局结算 · 一键拉黑")
        win.attributes("-topmost", True)
        win.geometry("620x460+200+80")

        result_txt = "胜利" if my_win else ("失败" if my_win is False else "未知")
        ttk.Label(win, text=f"本局结果: {result_txt}   选中行可拉黑/改备注(双击也可编辑备注)",
                  font=(FONT, 9), foreground="#555").pack(anchor="w", padx=10, pady=(8, 4))

        cols = ("camp", "name", "champion", "kda", "status")
        tree = ttk.Treeview(win, columns=cols, show="headings", height=16)
        headers = {"camp": "阵营", "name": "玩家", "champion": "英雄",
                   "kda": "战绩", "status": "状态"}
        widths = {"camp": 70, "name": 210, "champion": 90, "kda": 110, "status": 130}
        for c in cols:
            tree.heading(c, text=headers[c])
            tree.column(c, width=widths[c], anchor="w")
        tree.tag_configure("me", foreground="#1565c0", font=(FONT, 9, "bold"))
        tree.tag_configure("bl", foreground="#9e9e9e")
        vsb = ttk.Scrollbar(win, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=vsb.set)
        tree.pack(side="left", fill="both", expand=True, padx=(10, 0), pady=(0, 6))
        vsb.pack(side="left", fill="y", pady=(0, 6))

        items: list[str] = []
        for p in players:
            tags = []
            if p.get("is_me_team"):
                tags.append("me")
            if p.get("blacklisted"):
                tags.append("bl")
            camp = "我方" if p.get("is_me_team") else "敌方"
            status = ("✓ 已拉黑" + (f" · {p['notes'][:12]}" if p.get("notes") else "")) \
                if p.get("blacklisted") else "—"
            iid = tree.insert("", "end", values=(
                camp, p["name"], p["champion"], p["kda"], status), tags=tags)
            items.append(iid)

        def _selected_player() -> Optional[dict]:
            sel = tree.selection()
            if not sel:
                messagebox.showinfo("提示", "请先选中一个玩家", parent=win)
                return None
            idx = items.index(sel[0])
            return players[idx]

        def _refresh_item(idx: int) -> None:
            p = players[idx]
            tags = ["me"] if p.get("is_me_team") else []
            if p.get("blacklisted"):
                tags.append("bl")
            status = ("✓ 已拉黑" + (f" · {p['notes'][:12]}" if p.get("notes") else "")) \
                if p.get("blacklisted") else "—"
            tree.item(items[idx], values=(tree.item(items[idx], "values")[0], p["name"],
                                          p["champion"], p["kda"], status), tags=tags)

        def _on_add_or_edit() -> None:
            p = _selected_player()
            if p is None:
                return
            if p.get("blacklisted"):
                new = simpledialog.askstring("修改备注", "新的备注内容:",
                                             initialvalue=p.get("notes") or "", parent=win)
                if new is None:
                    return
                self.repo.update_notes(p["blacklist_id"], new)
                p["notes"] = new
                self._refresh_manager_if_open()
                _refresh_item(players.index(p))
                return
            note = simpledialog.askstring("拉黑玩家", f"拉黑 {p['name']} 的原因/备注(可留空):",
                                          parent=win)
            if note is None:
                return
            row = self.repo.add(puuid=p.get("puuid"), summoner_id=p.get("summoner_id"),
                                display_name=p["name"], notes=note or "")
            p["blacklisted"] = True
            p["blacklist_id"] = row["id"]
            p["notes"] = row.get("notes") or ""
            self._refresh_manager_if_open()
            _refresh_item(players.index(p))
            self._do_notify("已加入黑名单", f"{p['name']} 已加入本地黑名单")

        def _on_double(event) -> None:
            if tree.selection():
                _on_add_or_edit()

        def _auto_close() -> None:
            try:
                if win.winfo_exists():
                    win.destroy()
            except tk.TclError:
                pass

        btns = ttk.Frame(win)
        btns.pack(fill="x", padx=10, pady=(0, 10))
        ttk.Button(btns, text="拉黑选中 / 修改备注", command=_on_add_or_edit).pack(side="left")
        ttk.Button(btns, text="关闭", command=lambda: self._destroy_win(win)).pack(side="right")
        ttk.Label(btns, text=f"{AUTO_CLOSE_MS // 1000} 秒后自动收起, 不抢焦点",
                  font=(FONT, 8), foreground="#aaa").pack(side="right", padx=10)
        tree.bind("<Double-1>", _on_double)
        win.after(AUTO_CLOSE_MS, _auto_close)
        win.lift()

    def _reopen_last_eog(self) -> None:
        if not self._last_eog:
            messagebox.showinfo("提示", "还没有本局结算数据", parent=self.root)
            return
        self._open_eog_window(self._last_eog["players"], self._last_eog["game_id"],
                              self._last_eog["my_win"])

    # ----------------------------------------------------------- 黑名单管理
    def _open_manager_window(self) -> None:
        if self._manager is not None and self._manager.winfo_exists():
            self._manager.lift()
            self._refresh_manager_tree()
            return
        win = tk.Toplevel(self.root)
        self._manager = win
        win.title("黑名单管理")
        win.geometry("780x460+220+90")

        top = ttk.Frame(win)
        top.pack(fill="x", padx=10, pady=(8, 4))
        kw = tk.StringVar()
        ttk.Label(top, text="搜索:").pack(side="left")
        ttk.Entry(top, textvariable=kw, width=24).pack(side="left", padx=6)
        ttk.Button(top, text="刷新", command=self._refresh_manager_tree).pack(side="left", padx=6)
        ttk.Button(top, text="删除选中", command=self._delete_selected).pack(side="left", padx=6)
        ttk.Label(top, text=f"共 {self.repo.count()} 人(双击备注可编辑)", font=(FONT, 8),
                  foreground="#888").pack(side="right")
        kw.trace_add("write", lambda *_: self._refresh_manager_tree())

        cols = ("name", "puuid", "sid", "notes", "hits", "created", "seen")
        self._mgr_tree = ttk.Treeview(win, columns=cols, show="headings")
        headers = {"name": "玩家", "puuid": "PUUID", "sid": "SummonerId",
                   "notes": "备注", "hits": "命中", "created": "拉黑时间", "seen": "最近命中"}
        widths = {"name": 150, "puuid": 200, "sid": 90, "notes": 170,
                  "hits": 50, "created": 150, "seen": 150}
        for c in cols:
            self._mgr_tree.heading(c, text=headers[c])
            self._mgr_tree.column(c, width=widths[c], anchor="w")
        vsb = ttk.Scrollbar(win, orient="vertical", command=self._mgr_tree.yview)
        self._mgr_tree.configure(yscrollcommand=vsb.set)
        self._mgr_tree.pack(side="left", fill="both", expand=True, padx=(10, 0), pady=(0, 8))
        vsb.pack(side="left", fill="y", pady=(0, 8))
        self._mgr_tree.bind("<Double-1>", self._mgr_edit_note)
        kw.trace_add("write", lambda *_: self._refresh_manager_tree())
        self._refresh_manager_tree()

    def _refresh_manager_tree(self) -> None:
        tree = getattr(self, "_mgr_tree", None)
        if tree is None or not tree.winfo_exists():
            return
        kw = self._mgr_kw.get().strip() if getattr(self, "_mgr_kw", None) else ""
        tree.delete(*tree.get_children())
        for r in self.repo.all(kw or None):
            seen = (r.get("last_seen_at") or "")[:19]
            created = (r.get("created_at") or "")[:19]
            tree.insert("", "end", iid=str(r["id"]), values=(
                r.get("display_name") or "?", (r.get("puuid") or "")[:16],
                r.get("summoner_id") or "", r.get("notes") or "",
                r.get("hit_count") or 0, created, seen))

    def _refresh_manager_if_open(self) -> None:
        if self._manager is not None:
            try:
                if self._manager.winfo_exists():
                    self._refresh_manager_tree()
            except Exception:
                pass

    def _delete_selected(self) -> None:
        tree = self._mgr_tree
        sel = tree.selection()
        if not sel:
            messagebox.showinfo("提示", "请先选中要删除的条目", parent=self._manager)
            return
        if messagebox.askyesno("确认删除", "从黑名单移除所选条目？", parent=self._manager):
            for iid in sel:
                self.repo.delete(int(iid))
            self._refresh_manager_tree()

    def _mgr_edit_note(self, _event=None) -> None:
        sel = self._mgr_tree.selection()
        if not sel:
            return
        entry_id = int(sel[0])
        row = self.repo.get(entry_id)
        if not row:
            return
        new = simpledialog.askstring("编辑备注", f"{row.get('display_name')} 的备注:",
                                     initialvalue=row.get("notes") or "",
                                     parent=self._manager)
        if new is not None:
            self.repo.update_notes(entry_id, new)
            self._refresh_manager_tree()
