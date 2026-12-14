import tkinter as tk
from tkinter import ttk, messagebox, filedialog
import threading, queue, os, json, copy, socket, collections, logging, sys
import psutil
from core import (
    HOME,
    PROTOS,
    RIGHTS,
    LEVELS,
    UNITS,
    MODES,
    defaults,
    local,
    save,
    password,
    size,
    generate,
    Audit,
    validate,
)
from servers import Manager
from file_list import FileList

logging.basicConfig(handlers=[logging.NullHandler()])
# Windowed builds have no console. Some FTP library error paths call isatty().
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w")


def label(frame, text, **kw):
    w = ttk.Label(frame, text=text, **kw)
    w.pack(side="left", padx=5)
    return w


def bar(parent):
    f = ttk.Frame(parent)
    f.pack(fill="x", pady=4)
    return f


def button(f, text, fn, style="TButton"):
    b = ttk.Button(f, text=text, command=fn, style=style)
    b.pack(side="left", padx=3)
    return b


def entry(f, v, width=18, **kw):
    w = ttk.Entry(f, textvariable=v, width=width, **kw)
    w.pack(side="left", padx=4, expand=width >= 40, fill="x" if width >= 40 else "none")
    return w


def combo(f, v, items, width=16):
    w = ttk.Combobox(f, textvariable=v, values=items, width=width, state="readonly")
    w.pack(side="left", padx=3)
    return w


def tick(f, title, v):
    ttk.Checkbutton(f, text=title, variable=v).pack(side="left", padx=6)


def panel(f, title):
    w = ttk.LabelFrame(f, text=title, padding=10)
    w.pack(fill="x", pady=5)
    return w


def textview(f):
    box = ttk.Frame(f)
    box.pack(fill="both", expand=True)
    t = tk.Text(
        box,
        font=("Consolas", 10),
        bg="#102139",
        fg="#d8e9fb",
        wrap="none",
        state="disabled",
        height=5,
        padx=9,
        pady=7,
    )
    for side, orient in [("bottom", "horizontal"), ("right", "vertical")]:
        axis = "x" if side == "bottom" else "y"
        sb = ttk.Scrollbar(box, orient=orient, command=getattr(t, axis + "view"))
        sb.pack(side=side, fill=axis)
        t.configure(**{axis + "scrollcommand": sb.set})
    t.pack(fill="both", expand=True)
    return t


class App:
    def __init__(self, win):
        self.win = win
        self.file_list = None
        win.title("Portable File Server")
        win.minsize(940, 690)
        self.c = defaults()
        if (HOME / "settings.json").exists():
            self.c.update(json.loads((HOME / "settings.json").read_text("utf8")))
        else:
            (HOME / "share").mkdir(exist_ok=True)
        self.c["ports"].setdefault("TFTP", 69)
        win.geometry(self.c["geometry"])
        style = ttk.Style()
        style.theme_use("clam")
        win.option_add("*Font", "{Yu Gothic UI} 10")
        style.configure(
            ".", font=("Yu Gothic UI", 10), background="#f2f6fa", foreground="#17324a"
        )
        style.configure("TNotebook.Tab", padding=(14, 8))
        style.map("TNotebook.Tab", background=[("selected", "#ffffff")])
        style.configure("TButton", padding=(8, 5))
        style.configure("Go.TButton", background="#00685f", foreground="white")
        style.map("Go.TButton", background=[("active", "#00554e")])
        style.configure("Treeview", rowheight=28)
        self.audit = Audit(self.c)
        self.m = Manager(self.audit)
        self.events = queue.Queue()
        self.busy = False
        self.closing = False
        self.v = {
            k: (tk.BooleanVar if isinstance(v, bool) else tk.StringVar)(value=v)
            for k, v in self.c.items()
            if k not in ("users", "ports", "enabled")
        }
        self.port = {p: tk.StringVar(value=n) for p, n in self.c["ports"].items()}
        self.enabled = {p: tk.BooleanVar(value=p in self.c["enabled"]) for p in PROTOS}
        self.users = copy.deepcopy(self.c["users"])
        self.cancel = threading.Event()
        self.generating = False
        self.history = collections.deque(maxlen=3000)
        head = tk.Frame(win, bg="#112d47", padx=15, pady=10)
        head.pack(fill="x")
        tk.Label(
            head,
            text="Portable File Server",
            font=("Segoe UI Semibold", 16),
            bg="#112d47",
            fg="white",
        ).pack(side="left")
        self.status = tk.Label(head, bg="#112d47", fg="#84ecdc")
        self.status.pack(side="right")
        nb = ttk.Notebook(win)
        nb.pack(fill="both", expand=True, padx=12, pady=10)
        for title, fn in [
            ("ホーム", self.home),
            ("サーバー設定", self.network),
            ("ユーザー", self.accounts),
            ("テストファイル", self.generator),
            ("接続状況", self.connections),
            ("ログ", self.logs),
        ]:
            f = ttk.Frame(nb, padding=10)
            nb.add(f, text=title)
            fn(f)
        self.nb = nb
        win.protocol("WM_DELETE_WINDOW", self.quit)
        win.after(100, self.update)
        if self.c["auto"]:
            win.after(400, lambda: self.launch(auto=True))

    def error(self, e):
        self.audit.log("APP", str(e), "ERROR")
        messagebox.showerror("処理できません", str(e))

    def path(self, f, k, title, file=False):
        r = bar(f)
        label(r, title, width=16)
        entry(r, self.v[k], 45)

        def choose():
            s = (filedialog.askopenfilename if file else filedialog.askdirectory)()
            if s:
                self.v[k].set(
                    os.path.relpath(s, HOME)
                    if os.path.normcase(s).startswith(
                        os.path.normcase(str(HOME)) + os.sep
                    )
                    else s
                )

        if k == "root":
            button(r, "ファイル一覧", self.show_files)
        button(r, "参照", choose)
        if not file:
            button(r, "開く", lambda: self.open(k))

    def show_files(self):
        if self.file_list is None or not self.file_list.winfo_exists():
            self.file_list = FileList(self.win, self.v["root"])
        else:
            self.file_list.deiconify()
            self.file_list.lift()
            self.file_list.refresh()

    def open(self, k):
        p = local(self.v[k].get() or self.v["root"].get())
        if p.is_dir():
            os.startfile(p)
        else:
            self.error("フォルダがありません")

    def home(self, f):
        r = bar(f)
        button(r, "有効なサーバーを起動", self.launch, "Go.TButton")
        button(r, "すべて停止", self.m.stop)
        button(r, "設定を保存", self.apply)
        label(r, "設定変更は全停止後に保存してください。")
        self.states = {}
        for p in PROTOS:
            r = bar(f)
            label(r, p, width=17, font=("Segoe UI Semibold", 11))
            self.states[p] = label(r, "停止", width=38)
            button(r, "起動", lambda p=p: self.launch(p))
            button(r, "停止", lambda p=p: self.m.stop(p))
        self.path(f, "root", "公開フォルダ")
        label(
            bar(f),
            "TFTP は認証なし、FTP・TFTP は平文です。自己署名証明書を使う場合は指紋を照合してください。",
        )
        r = bar(f)
        label(r, "リアルタイムログ")
        button(r, "詳細を表示", lambda: self.nb.select(5))
        tick(r, "自動スクロール", self.v["scroll"])
        self.live = textview(f)

    def generator(self, f):
        a = panel(f, "ファイル設定")
        r = bar(a)
        label(r, "ファイル名", width=16)
        entry(r, self.v["name"], 50)
        r = bar(a)
        label(r, "サイズ", width=16)
        entry(r, self.v["number"])
        combo(r, self.v["unit"], list(UNITS), 6)
        self.convert = label(r, "")

        def calc(*_):
            try:
                t = f"{size(self.values())} バイト"
            except Exception:
                t = "整数を指定してください"
            self.convert.configure(text=t)

        for k in ("number", "unit"):
            self.v[k].trace_add("write", calc)
        calc()
        r = bar(a)
        label(r, "生成方式", width=16)
        combo(r, self.v["mode"], MODES, 23)
        label(r, "文字列")
        entry(r, self.v["pattern"], 24)
        self.path(a, "dest", "保存先（空欄＝公開）")
        tick(bar(a), "SHA-256 を計算", self.v["digest"])
        r = bar(f)
        button(r, "生成開始", self.make, "Go.TButton")
        button(r, "キャンセル", self.cancel.set)
        self.progress = ttk.Progressbar(f, maximum=1)
        self.progress.pack(fill="x", pady=10)
        self.result = ttk.Label(f, wraplength=860)
        self.result.pack(anchor="w")

    def values(self):
        return {k: v.get() for k, v in self.v.items()}

    def make(self):
        if self.generating:
            return
        c = self.values()
        try:
            from core import valid_name

            valid_name(c["name"])
            n = size(c)
            target = local(c["dest"] or c["root"]) / c["name"]
            if (
                target.resolve()
                in [
                    HOME / "settings.json",
                    HOME / "settings.tmp",
                    *[
                        local(self.c[k]).resolve()
                        for k in ("cert", "key", "host")
                        if self.c[k]
                    ],
                ]
                or (HOME / "keys").resolve() in target.resolve().parents
            ):
                raise ValueError("設定・鍵と別の名前を指定してください")
            overwrite = target.exists()
            if overwrite and not messagebox.askyesno(
                "上書き確認", f"{target} を置き換えますか？"
            ):
                return
        except Exception as e:
            return self.error(e)
        self.generating = True
        self.cancel.clear()
        self.ratio = 0
        self.result.configure(text="生成中…")

        def work():
            try:
                msg = generate(
                    c,
                    self.cancel,
                    lambda d, n: setattr(self, "ratio", d / n),
                    overwrite,
                )
                self.ratio = 1
                level = "INFO"
            except Exception as e:
                msg = f"生成未完了 {target} 指定 {n} B  {e}"
                level = "WARN" if isinstance(e, InterruptedError) else "ERROR"
            self.audit.log("FILE", msg, level)
            self.events.put(("file", msg))

        threading.Thread(target=work, daemon=True).start()

    def network(self, f):
        r = bar(f)
        label(r, "待受 IPv4")
        entry(r, self.v["ip"], 16)
        self.nic = ttk.Combobox(r, state="readonly", width=38)
        self.nic.pack(side="left", padx=4)
        self.nic.bind(
            "<<ComboboxSelected>>",
            lambda _: self.v["ip"].set(self.nic.get().split()[0]),
        )
        button(r, "一覧更新", self.refresh)
        self.refresh()
        a = panel(
            f,
            "一括起動の対象とポート（TFTP のみ UDP）  /  FTP と Explicit は同じ番号で共用",
        )
        for group in [PROTOS[:2], PROTOS[2:]]:
            r = bar(a)
            for p in group:
                tick(r, p, self.enabled[p])
                entry(r, self.port[p], 7)
        r = bar(a)
        label(r, "TFTP 権限（認証なし）")
        for k, title in [
            ("tftp_read", "ダウンロード"),
            ("tftp_write", "アップロード"),
            ("tftp_overwrite", "上書き"),
        ]:
            tick(r, title, self.v[k])
        r = bar(a)
        label(r, "PASV")
        entry(r, self.v["low"], 7)
        label(r, "～")
        entry(r, self.v["high"], 7)
        label(r, "通知 IP（空欄＝自動）")
        entry(r, self.v["pasv"], 16)
        r = bar(a)
        label(r, "最大同時接続数")
        entry(r, self.v["limit"], 7)
        label(r, "タイムアウト（秒）")
        entry(r, self.v["timeout"], 7)
        tick(r, "起動時に自動で待受開始", self.v["auto"])
        a = panel(f, "暗号化  /  空欄は初回に自動生成し、次回以降も再利用")
        for k, t in [
            ("cert", "TLS 証明書 PEM"),
            ("key", "TLS 秘密鍵 PEM"),
            ("host", "SSH ホスト鍵"),
        ]:
            self.path(a, k, t, True)
        r = bar(f)
        button(r, "設定を保存", self.apply, "Go.TButton")
        button(r, "鍵生成・指紋確認", self.keys)
        button(r, "接続とFWの確認", self.help)
        button(r, "初期化", self.reset)

    def refresh(self):
        self.nic["values"] = ["0.0.0.0  全インターフェース"] + [
            f"{a.address}  {n}"
            for n, aa in psutil.net_if_addrs().items()
            for a in aa
            if a.family == socket.AF_INET
        ]

    def keys(self):
        try:
            from secure import fingerprints

            messagebox.showinfo("鍵の指紋", fingerprints(self.values()))
        except Exception as e:
            self.error(f"鍵を読み込めません。形式とパスを確認してください。\n{e}")

    def help(self):
        ports = "\n".join(
            f"{p}   {'UDP' if p=='TFTP' else 'TCP'} {n.get()}"
            for p, n in self.port.items()
        )
        messagebox.showinfo(
            "接続を確認",
            ports
            + f'\nPASV   TCP {self.v["low"].get()} ～ {self.v["high"].get()}\n\nTFTP は要求用 UDP と転送ごとの動的 UDP を使用します。試験 LAN に限定してください。\n127.0.0.1 は同じ PC 専用です。待受 IP、起動状態、経路、認証、FTPS 方式、PASV 通知先を確認してください。\nWindows Defender ファイアウォールの詳細設定 → 受信の規則 → 新しい規則 → ポート。使用する TCP / UDP ポートと PASV 範囲だけを試験用プロファイル、接続元 IP に限定して許可してください。アクティブ方式ではクライアント側の受信も確認してください。',
        )

    def accounts(self, f):
        r = bar(f)
        self.userbox = ttk.Combobox(r, width=24, state="readonly")
        self.userbox.pack(side="left")
        self.userbox.bind(
            "<<ComboboxSelected>>", lambda _: self.edit(self.userbox.get())
        )
        button(r, "新規", lambda: self.edit(""))
        button(r, "匿名接続", lambda: self.edit("anonymous"))
        button(r, "削除", self.delete)
        a = panel(f, "共通アカウント  /  anonymous は FTP・FTPS 専用")
        self.uname = tk.StringVar()
        self.pw = tk.StringVar()
        self.pub = tk.StringVar()
        self.active = tk.BooleanVar()
        r = bar(a)
        label(r, "ユーザー名", width=17)
        self.ue = entry(r, self.uname, 25)
        tick(r, "有効", self.active)
        r = bar(a)
        label(r, "新パスワード", width=17)
        self.pe = entry(r, self.pw, 25, show="●")
        label(r, "既存ユーザーは空欄で維持")
        r = bar(a)
        label(r, "SSH 公開鍵（1行）", width=17)
        self.ke = entry(r, self.pub, 44)
        a = panel(f, "アクセス権限")
        self.right = {k: tk.BooleanVar() for k in RIGHTS}
        for i, (k, t) in enumerate(RIGHTS.items()):
            if i % 4 == 0:
                r = bar(a)
            tick(r, t, self.right[k])
        button(bar(a), "すべて許可", lambda: [v.set(True) for v in self.right.values()])
        r = bar(f)
        button(r, "ユーザーを登録・保存", self.register, "Go.TButton")
        label(r, "全サーバーを停止してから登録してください。")
        self.userlist = label(bar(f), "")
        self.edit("")

    def edit(self, name):
        self.original = name
        self.userbox["values"] = list(self.users)
        self.userbox.set(name)
        u = self.users.get(name, {})
        anon = name == "anonymous"
        self.uname.set(name)
        self.active.set(u.get("active", not anon))
        self.pub.set(u.get("pub", ""))
        self.pw.set("")
        for w in (self.ue, self.pe, self.ke):
            w.configure(state="disabled" if anon else "normal")
        for k, v in self.right.items():
            v.set(k in u.get("rights", "lr"))
        self.userlist.configure(
            text="匿名接続  "
            + ("有効" if self.users.get("anonymous", {}).get("active") else "無効")
            + f"     登録数  {len(self.users)}"
        )

    def register(self):
        if not self.idle():
            return
        name = self.uname.get().strip()
        pw = self.pw.get()
        pub = self.pub.get().strip()
        if (
            not name
            or len(name) > 64
            or not name.isprintable()
            or " " in name
            or (
                name != self.original
                and (name in self.users or name.lower() == "anonymous")
            )
        ):
            return self.error(
                "ユーザー名が重複しているか使用できません。匿名接続は専用ボタンから設定してください。"
            )
        old = self.users.get(self.original, {}).get("hash", "")
        if name != "anonymous" and not (pw or old or pub):
            return self.error("パスワードか公開鍵を指定してください")
        if pub:
            try:
                from secure import public

                public(pub)
            except Exception:
                return self.error("OpenSSH 形式の公開鍵を1行で指定してください")
        users = copy.deepcopy(self.users)
        users.pop(self.original, None)
        users[name] = dict(
            active=self.active.get(),
            hash=password(pw) if pw else old,
            pub=pub,
            rights="".join(k for k, v in self.right.items() if v.get()),
        )
        self.save_users(users, name)

    def delete(self):
        if (
            self.idle()
            and self.original in self.users
            and messagebox.askyesno("削除", self.original + " を削除しますか？")
        ):
            u = copy.deepcopy(self.users)
            del u[self.original]
            self.save_users(u, "")

    def save_users(self, u, name):
        try:
            save(dict(self.c, users=u))
        except Exception as e:
            return self.error(e)
        self.c["users"] = self.users = u
        self.edit(name)
        self.audit.log("APP", "ユーザー設定を保存しました")

    def connections(self, f):
        r = bar(f)
        button(r, "選択した接続を切断", self.drop)
        label(
            r, "アップロードなど総量を取得できない転送では進捗を「不明」と表示します。"
        )
        cols = "ID 方式 送信元IP ポート ユーザー 開始 継続秒 処理 ファイル 転送B 進捗 B/s".split()
        tree = self.tree = ttk.Treeview(
            f, columns=cols, show="headings", selectmode="browse"
        )
        for k, w in zip(cols, [55, 110, 115, 65, 95, 75, 65, 100, 140, 90, 70, 95]):
            tree.heading(k, text=k)
            tree.column(k, width=w, minwidth=48, stretch=False)
        for side, orient in [("bottom", "horizontal"), ("right", "vertical")]:
            axis = "x" if side == "bottom" else "y"
            sb = ttk.Scrollbar(f, orient=orient, command=getattr(tree, axis + "view"))
            sb.pack(side=side, fill=axis)
            tree.configure(**{axis + "scrollcommand": sb.set})
        tree.pack(fill="both", expand=True)

    def drop(self):
        with self.m.lock:
            for i in self.tree.selection():
                if i in self.m.sessions:
                    self.m.sessions[i].stop()

    def logs(self, f):
        r = bar(f)
        label(r, "検索")
        self.query = tk.StringVar()
        entry(r, self.query, 18)
        self.protocol = tk.StringVar(value="全方式")
        self.severity = tk.StringVar(value="全レベル")
        self.sid = tk.StringVar()
        combo(r, self.protocol, ["全方式", *PROTOS, "APP", "FILE"], 15)
        combo(r, self.severity, ["全レベル", *LEVELS], 11)
        label(r, "ID")
        entry(r, self.sid, 7)
        button(r, "絞り込み", self.filter)
        button(r, "解除", self.clearfilter)
        self.filters = ("", "全方式", "全レベル", "")
        r = bar(f)
        button(r, "表示をクリア", self.clear)
        button(r, "コピー", self.copylog)
        button(r, "書き出す", self.export)
        tick(r, "自動スクロール", self.v["scroll"])
        self.detail = textview(f)
        r = bar(f)
        tick(r, "日別に自動保存", self.v["save"])
        label(r, "記録レベル以上")
        combo(r, self.v["level"], LEVELS, 9)
        button(r, "ログ設定を反映", self.applylogs)
        self.path(f, "logs", "ログ保存先")
        self.notice = label(bar(f), "")

    def applylogs(self):
        try:
            c = dict(
                self.c,
                **{k: self.v[k].get() for k in ("save", "level", "logs", "scroll")},
            )
            validate(c)
            if c["save"]:
                local(c["logs"]).mkdir(exist_ok=True, parents=True)
            save(c)
            self.c.update(c)
            self.audit.error = ""
            self.audit.log("APP", "ログ設定を保存しました")
        except Exception as e:
            self.error(e)

    def clearfilter(self):
        self.query.set("")
        self.protocol.set("全方式")
        self.severity.set("全レベル")
        self.sid.set("")
        self.filter()

    def match(self, event):
        q, p, l, s = self.filters
        level, proto, sid, line = event
        return (
            (not q or q in line.lower())
            and p in ("全方式", proto)
            and l in ("全レベル", level)
            and (not s or s.zfill(4) == sid)
        )

    def filter(self):
        self.filters = (
            self.query.get().lower(),
            self.protocol.get(),
            self.severity.get(),
            self.sid.get().strip(),
        )
        self.render(self.detail, [x[3] for x in self.history if self.match(x)], True)

    def clear(self):
        self.history.clear()
        for t in [self.live, self.detail]:
            self.render(t, [], True)

    def copylog(self):
        t = self.detail
        self.win.clipboard_clear()
        self.win.clipboard_append(
            t.get("sel.first", "sel.last")
            if t.tag_ranges("sel")
            else t.get("1.0", "end-1c")
        )

    def export(self):
        p = filedialog.asksaveasfilename(
            defaultextension=".txt", filetypes=[("テキスト", "*.txt")]
        )
        if p:
            try:
                with open(p, "w", encoding="utf-8-sig") as out:
                    out.write(self.detail.get("1.0", "end-1c"))
            except OSError as e:
                self.error(e)

    def render(self, t, lines, reset=False):
        if not lines and not reset:
            return
        t.configure(state="normal")
        if reset:
            t.delete("1.0", "end")
        if lines:
            t.insert("end", "\n".join(lines) + "\n")
        excess = int(t.index("end-1c").split(".")[0]) - 3001
        if excess > 0:
            t.delete("1.0", f"{excess+1}.0")
        if self.v["scroll"].get():
            t.see("end")
        t.configure(state="disabled")

    def idle(self):
        if self.busy or self.m.listeners or self.m.sessions:
            self.error("起動処理と接続がすべて終了してから操作してください")
            return False
        return True

    def config(self):
        c = self.values()
        if not all(
            str(x).isdecimal()
            for x in [
                c["low"],
                c["high"],
                c["limit"],
                c["timeout"],
                *[v.get() for v in self.port.values()],
            ]
        ):
            raise ValueError("ポート、接続数、タイムアウトは整数で指定してください")
        for k in ["low", "high", "limit", "timeout"]:
            c[k] = int(c[k])
        c.update(
            enabled=[p for p, v in self.enabled.items() if v.get()],
            ports={p: int(v.get()) for p, v in self.port.items()},
            users=self.users,
            geometry=f"{self.win.winfo_width()}x{self.win.winfo_height()}",
        )
        validate(c)
        return c

    def apply(self):
        if not self.idle():
            return False
        try:
            c = self.config()
            save(c)
            self.c.update(c)
            self.audit.log("APP", "設定を保存しました")
            return True
        except Exception as e:
            self.error(e)
            return False

    def reset(self):
        if not self.idle() or self.generating:
            return
        if messagebox.askyesno(
            "初期化",
            "ユーザーを含む設定を初期化しますか？ 鍵・ログ・公開ファイルは残します。",
        ):
            c = defaults()
            (HOME / "share").mkdir(exist_ok=True)
            save(c)
            self.c.update(c)
            for k, v in self.v.items():
                v.set(c[k])
            for p in PROTOS:
                self.port[p].set(c["ports"][p])
                self.enabled[p].set(p in c["enabled"])
            self.users = {}
            self.edit("")
            self.win.geometry(c["geometry"])
            self.clearfilter()

    def launch(self, p=None, auto=False):
        if self.busy or self.closing:
            return
        if not self.m.listeners:
            if not self.apply():
                return
        else:
            try:
                c = self.config()
                if any(
                    c[k] != self.c[k]
                    for k in (
                        "ip",
                        "root",
                        "ports",
                        "low",
                        "high",
                        "pasv",
                        "cert",
                        "host",
                        "key",
                        "limit",
                        "timeout",
                        "enabled",
                        "tftp_read",
                        "tftp_write",
                        "tftp_overwrite",
                    )
                ):
                    return self.error("設定変更は全停止してから反映してください")
            except Exception as e:
                return self.error(e)
        names = [p] if p else list(self.c["enabled"])
        if not names:
            return self.error("サーバー設定で起動対象を選んでください")
        if (
            set(names) & set(PROTOS[:2])
            and self.c["ports"]["FTP"] == self.c["ports"][PROTOS[1]]
            and set(PROTOS[:2]) <= set(self.c["enabled"])
        ):
            names = list(dict.fromkeys(names + PROTOS[:2]))
        if "TFTP" in names and not (self.c["tftp_read"] or self.c["tftp_write"]):
            return self.error("TFTP のダウンロードまたはアップロードを許可してください")
        if set(names) - {"TFTP"} and not any(u["active"] for u in self.users.values()):
            return self.error("ユーザー画面で有効なアカウントを登録してください")
        self.busy = True

        def work():
            try:
                self.m.start(self.c, names)
                err = None
            except Exception as e:
                err = f"起動失敗  {e}"
            self.events.put(("launch", err))

        threading.Thread(target=work, daemon=True).start()

    def update(self):
        while not self.events.empty():
            kind, msg = self.events.get()
            if kind == "file":
                self.generating = False
                self.result.configure(text=msg)
            else:
                self.busy = False
                if msg and not self.closing:
                    self.error(msg)
        if hasattr(self, "ratio"):
            self.progress["value"] = self.ratio
            if self.generating:
                self.result.configure(text=f"生成中… {self.ratio:.1%}")
        if self.closing and not self.busy:
            self.m.stop()
        if self.m.lock.acquire(False):
            try:
                rows = {sid: s.row() for sid, s in self.m.sessions.items()}
                keys = list(self.m.listeners)
            finally:
                self.m.lock.release()
            for sid in self.tree.get_children():
                if sid not in rows:
                    self.tree.delete(sid)
            for sid, row in rows.items():
                if self.tree.exists(sid):
                    self.tree.item(sid, values=row)
                else:
                    self.tree.insert("", "end", iid=sid, values=row)
            for p, w in self.states.items():
                group = next((k for k in keys if p in k), ())
                w.configure(
                    text=("● 稼働中  " if group else "○ 停止中  ")
                    + ("UDP " if p == "TFTP" else "")
                    + f'{self.c["ip"]}:{self.c["ports"][p]}'
                    + ("  共用" if len(group) > 1 else ""),
                    foreground="#00685f" if group else "#526579",
                )
            self.status.configure(
                text=(
                    "終了処理中"
                    if self.closing
                    else (
                        "起動中…"
                        if self.busy
                        else f'待受 {len(keys)}    接続 {len(rows)} / {self.c["limit"]}'
                    )
                )
            )
            if self.closing and not (rows or self.generating or self.busy):
                self.audit.close()
                self.win.destroy()
                return
        events = []
        for _ in range(300):
            try:
                events.append(self.audit.ui.get_nowait())
            except queue.Empty:
                break
        self.history.extend(events)
        self.render(self.live, [x[3] for x in events])
        self.render(self.detail, [x[3] for x in events if self.match(x)])
        self.notice.configure(
            text=f"画面は直近3000行  キュー超過による欠落（画面 / 保存） {self.audit.lost}  {self.audit.error}"
        )
        self.win.after(150, self.update)

    def quit(self):
        if self.closing:
            return
        try:
            if not self.m.listeners and not self.busy:
                try:
                    self.c.update(self.config())
                except Exception as e:
                    if not messagebox.askyesno(
                        "設定に誤りがあります",
                        f"{e}\n以前の設定を維持して終了しますか？",
                    ):
                        return
            for k in (
                "name",
                "unit",
                "number",
                "mode",
                "pattern",
                "dest",
                "digest",
                "scroll",
            ):
                self.c[k] = self.v[k].get()
            self.c["geometry"] = f"{self.win.winfo_width()}x{self.win.winfo_height()}"
            save(self.c)
        except Exception as e:
            self.error(e)
        self.closing = True
        self.cancel.set()


if __name__ == "__main__":
    win = tk.Tk()
    try:
        app = App(win)
    except Exception as e:
        messagebox.showerror(
            "起動できません", f"設定ファイルと書込権限を確認してください。\n{e}"
        )
        win.destroy()
    else:
        win.mainloop()
