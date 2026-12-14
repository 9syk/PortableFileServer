"""Non-modal browser for copying individual public file names."""

import os
import queue
import threading
import tkinter as tk
from tkinter import ttk

from core import allowed, check, local

LIMIT = 20000


def scan(folder, recursive, cancel, results):
    rows = []
    skipped = 0
    pending = [folder]
    try:
        check(folder, folder)
        while pending and len(rows) < LIMIT:
            if cancel.is_set():
                return
            current = pending.pop()
            try:
                check(current, folder)
                with os.scandir(current) as entries:
                    for item in entries:
                        if cancel.is_set():
                            return
                        try:
                            if item.is_dir(follow_symlinks=False):
                                if recursive and allowed(item.path, folder):
                                    pending.append(current / item.name)
                            elif item.is_file(follow_symlinks=False) and allowed(
                                item.path, folder
                            ):
                                rows.append(
                                    (
                                        item.name,
                                        str(current.relative_to(folder)),
                                        item.stat(follow_symlinks=False).st_size,
                                    )
                                )
                                if len(rows) == LIMIT:
                                    break
                        except OSError:
                            skipped += 1
            except OSError:
                if current == folder:
                    raise
                skipped += 1
        rows.sort(key=lambda row: (row[0].casefold(), row[1].casefold()))
        note = f"{len(rows):,} 件" if rows else "ファイルはありません"
        if len(rows) == LIMIT:
            note += "（表示上限）"
        if skipped:
            note += f"　読み取れなかった項目 {skipped} 件"
    except (OSError, ValueError) as exc:
        note = f"公開フォルダを読み込めません。{exc}"
    results.put((rows, note))


class FileList(tk.Toplevel):
    def __init__(self, parent, root_var):
        super().__init__(parent)
        self.title("ファイル一覧")
        self.geometry("760x470")
        self.minsize(510, 300)
        self.root_var = root_var
        self.recursive = tk.BooleanVar(self, False)
        self.cancel = threading.Event()
        self.timer = None
        self.names = {}
        self.paths = {}
        body = ttk.Frame(self, padding=14)
        body.pack(fill="both", expand=True)
        toolbar = ttk.Frame(body)
        toolbar.pack(fill="x")
        ttk.Button(toolbar, text="更新", command=self.refresh).pack(side="right")
        ttk.Checkbutton(
            toolbar,
            text="サブフォルダを含める",
            variable=self.recursive,
            command=self.refresh,
        ).pack(side="right", padx=8)
        ttk.Label(
            toolbar,
            text="列をクリックしてコピー",
            font=("Yu Gothic UI", 11, "bold"),
        ).pack(side="left")
        self.path = ttk.Label(body, foreground="#526579")
        self.path.pack(fill="x", pady=(5, 10))
        self.status = ttk.Label(body, foreground="#00685f")
        self.status.pack(side="bottom", fill="x", pady=(9, 0))
        self.bind("<Configure>", self.wrap)
        table = ttk.Frame(body)
        table.pack(fill="both", expand=True)
        table.columnconfigure(0, weight=1)
        table.rowconfigure(0, weight=1)
        tree = self.tree = ttk.Treeview(
            table,
            columns=("file", "folder", "size"),
            show="headings",
            selectmode="browse",
        )
        for key, title, width in [
            ("file", "ファイル名（名前をコピー）", 320),
            ("folder", "フォルダ（相対パスをコピー）", 220),
            ("size", "サイズ（バイト）", 140),
        ]:
            tree.heading(key, text=title, anchor="w")
            tree.column(
                key,
                width=width,
                minwidth=width,
                anchor="e" if key == "size" else "w",
                stretch=key != "size",
            )
        tree.grid(row=0, column=0, sticky="nsew")
        for axis, orient, row, col in [
            ("y", "vertical", 0, 1),
            ("x", "horizontal", 1, 0),
        ]:
            scroll = ttk.Scrollbar(
                table, orient=orient, command=getattr(tree, axis + "view")
            )
            scroll.grid(row=row, column=col, sticky="nsew")
            tree.configure(**{axis + "scrollcommand": scroll.set})
        tree.bind("<ButtonRelease-1>", self.clicked)
        tree.bind("<Control-c>", lambda _: self.copy(tree.focus()))
        tree.bind("<Return>", lambda _: self.copy(tree.focus()))
        self.bind("<F5>", lambda _: self.refresh())
        self.bind("<Escape>", lambda _: self.destroy())
        self.refresh()

    def wrap(self, event):
        if event.widget is self:
            for label in (self.path, self.status):
                label.configure(wraplength=max(460, event.width - 36))

    def stop_scan(self):
        self.cancel.set()
        if self.timer:
            self.after_cancel(self.timer)
            self.timer = None

    def destroy(self):
        self.stop_scan()
        super().destroy()

    def refresh(self):
        self.stop_scan()
        self.tree.delete(*self.tree.get_children())
        self.names.clear()
        self.paths.clear()
        source = self.root_var.get()
        if not source:
            self.path.configure(text="")
            self.status.configure(text="ホームで公開フォルダを選択してください。")
            return
        folder = local(source)
        self.path.configure(text=str(folder))
        self.status.configure(text="読み込み中…")
        self.cancel = threading.Event()
        results = queue.SimpleQueue()
        threading.Thread(
            target=scan,
            args=(folder, self.recursive.get(), self.cancel, results),
            daemon=True,
        ).start()
        self.timer = self.after(30, self.poll, results)

    def poll(self, results):
        try:
            rows, note = results.get_nowait()
        except queue.Empty:
            self.timer = self.after(50, self.poll, results)
            return
        self.populate(rows, note, 0)

    def populate(self, rows, note, start):
        # Limit each Tk event to a small batch even for very large directories.
        for name, folder, size in rows[start : start + 200]:
            row = self.tree.insert(
                "", "end", values=(name, "/" if folder == "." else folder, f"{size:,}")
            )
            self.names[row] = name
            self.paths[row] = (
                os.path.join(folder, name) if folder != "." else name
            ).replace("\\", "/")
        if start + 200 < len(rows):
            self.timer = self.after(5, self.populate, rows, note, start + 200)
        else:
            self.timer = None
            self.status.configure(text=note)

    def clicked(self, event):
        if self.tree.identify_region(event.x, event.y) == "cell":
            column = self.tree.identify_column(event.x)
            if column in ("#1", "#2"):
                self.copy(self.tree.identify_row(event.y), column == "#2")

    def copy(self, row, relative=False):
        if row not in self.names:
            return
        name = self.paths[row] if relative else self.names[row]
        try:
            self.master.clipboard_clear()
            self.master.clipboard_append(name)
        except tk.TclError:
            self.status.configure(
                text="コピーできませんでした。もう一度クリックしてください。"
            )
        else:
            self.status.configure(text=f"コピーしました　{name}")
