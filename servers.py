import socket, threading, time, os, sys, itertools, copy
from types import SimpleNamespace
from pathlib import Path
from pyftpdlib.ioloop import IOLoop
from pyftpdlib.handlers import FTPHandler
from pyftpdlib.authorizers import DummyAuthorizer, AuthenticationFailed
from pyftpdlib.filesystems import AbstractedFS
from core import PROTOS, auth, local, allowed, check, validate, stamp


class Session:
    def __init__(self, manager, proto, sock, addr):
        self.manager = manager
        self.proto = proto
        self.sock = sock
        self.addr = addr
        self.sid = f"{next(manager.ids):04d}"
        self.user = "-"
        self.start = stamp()
        self.since = time.monotonic()
        self.abort = threading.Event()
        self.op = "接続"
        self.transfer = None

    def log(self, msg, level="INFO"):
        self.manager.audit.log(self.proto, msg, level, self.sid, self.user)

    def stop(self):
        self.abort.set()
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def row(self):
        t = self.transfer
        return (
            self.sid,
            self.proto,
            *self.addr,
            self.user,
            self.start[11:19],
            int(time.monotonic() - self.since),
            self.op,
            *(t.row() if t else ("", "", "", "")),
        )


class Transfer:
    def __init__(self, s, path, upload, offset=0):
        self.s = s
        self.path = Path(path)
        self.upload = upload
        self.offset = offset
        self.count = 0
        self.start = time.monotonic()
        self.when = stamp()
        self.total = self.length()
        self.label = "アップロード" if upload else "ダウンロード"
        s.transfer = self
        s.op = self.label
        s.log(f"{self.label} 開始 {path} offset={offset} size={self.total}")

    def length(self):
        try:
            return self.path.stat().st_size
        except OSError:
            return "?"

    def row(self):
        rate = int(self.count / max(0.001, time.monotonic() - self.start))
        pct = (
            "不明"
            if self.upload or not isinstance(self.total, int) or not self.total
            else f"{100*(self.count+self.offset)/self.total:.1f}%"
        )
        return self.path.name, self.count, pct, rate

    def finish(self, ok):
        elapsed = time.monotonic() - self.start
        self.s.log(
            f'{self.label} {"完了" if ok else "失敗・中断"} {self.path} size={self.length()} transferred={self.count} B start={self.when} elapsed={elapsed:.6f}s {self.row()[-1]} B/s',
            "INFO" if ok else "WARN",
        )
        if self.s.transfer is self:
            self.s.transfer = None
            self.s.op = "待機"


class Files(AbstractedFS):
    def ftp2fs(self, ftppath):
        if ":" in ftppath or "\x00" in ftppath:
            raise PermissionError(13, "Invalid path")
        return super().ftp2fs(ftppath)

    def validpath(self, p):
        return allowed(p, self.root)

    def listdir(self, p):
        result = []
        with os.scandir(p) as entries:
            for entry in entries:
                if len(result) >= 20000:
                    raise OSError(22, "Directory too large")
                if allowed(entry.path, self.root):
                    result.append(entry.name)
        return result

    def chdir(self, p):
        if not os.path.isdir(p):
            raise NotADirectoryError(20, "Not a directory")
        self.cwd = self.fs2ftp(p)

    def open(self, p, mode):
        check(p, self.root)
        if mode != "rb" and "o" not in self.cmd_channel.rights:
            mode = "xb"
        return open(p, mode)

    def rename(self, src, dst):
        check(src, self.root)
        check(dst, self.root)
        if Path(src) == Path(self.root):
            raise PermissionError(13, "Denied")
        os.rename(src, dst)


def ftp_factory(c, names):
    tls = any("FTPS" in p for p in names)
    implicit = PROTOS[2] in names
    base = FTPHandler
    if tls:
        from secure import tls_base

        base = tls_base(c)

    class Users(DummyAuthorizer):
        def validate_authentication(self, username, password, handler):
            if not auth(c, username, password):
                raise AuthenticationFailed("Authentication failed.")
            handler.rights = c["users"][username]["rights"]

        def get_home_dir(self, u):
            return str(local(c["root"]).absolute())

        def get_perms(self, u):
            r = c["users"][u]["rights"]
            return (
                "e" + r.replace("o", "").replace("x", "d") + ("a" if "w" in r else "")
            )

        def has_perm(self, u, perm, path=None):
            return perm in self.get_perms(u)

        def get_msg_login(self, u):
            return "Login successful."

        def get_msg_quit(self, u):
            return "Goodbye."

    class Passive(base.passive_dtp):
        timeout = c["timeout"]

        def listen(self, backlog):
            try:
                if not self.socket.getsockname()[1]:
                    raise OSError("PASV ポートが使用できません")
                return super().listen(backlog)
            except OSError:
                self.close()
                raise

        def bind(self, addr):
            if not addr[1]:
                self.close()
                raise OSError(98, "Passive ports exhausted")
            return super().bind(addr)

    class Data(base.dtp_handler):
        timeout = c["timeout"]

        def __init__(self, sock, cmd_channel):
            self.session = cmd_channel.session
            self.reported = False
            self.session.log(f"データ接続 {sock.getpeername()} -> {sock.getsockname()}")
            super().__init__(sock, cmd_channel)

        def handle_failed_ssl_handshake(self):
            self.session.log("データ TLS 失敗", "ERROR")
            super().handle_failed_ssl_handshake()

        def handle_ssl_established(self):
            self.session.log("データ TLS " + cipher(self))

        def close(self):
            if not self.reported:
                self.session.log("データ接続終了")
                self.reported = True
            super().close()

    def cipher(h):
        return f"{h.socket.get_protocol_version_name()} {h.socket.get_cipher_name()}"

    class Control(base):
        authorizer = Users()
        abstracted_fs = Files
        passive_dtp = Passive
        dtp_handler = Data
        timeout = c["timeout"]
        passive_ports = range(c["low"], c["high"] + 1)
        masquerade_address = c["pasv"] or None
        tls_control_required = "FTP" not in names
        tls_data_required = tls_control_required
        permit_foreign_addresses = False
        permit_privileged_ports = False
        banner = "Portable File Server"
        rights = ""

        def __init__(self, sock, server, ioloop):
            self.session = server.session
            super().__init__(sock, server, ioloop)

        def handle(self):
            if implicit:
                self.secure_connection(self.ssl_context)
            else:
                super().handle()

        def handle_ssl_established(self):
            self.session.proto = PROTOS[2 if implicit else 1]
            self.tls_data_required = True
            self.session.log("TLS 成功 " + cipher(self))
            if implicit:
                super().handle()

        def handle_failed_ssl_handshake(self):
            self.session.log("TLS 失敗", "ERROR")
            super().handle_failed_ssl_handshake()

        def ftp_AUTH(self, line):
            if (
                self.authenticated
                or self.data_channel
                or self._dtp_acceptor
                or self._dtp_connector
            ):
                return self.respond("503 AUTH before login only.")
            super().ftp_AUTH(line)

        def pre_process_command(self, line, cmd, arg):
            if cmd in ("PASS", "ACCT", "ADAT"):
                line = cmd + " ********"
            elif cmd not in self.proto_cmds:
                line = "Unknown command"
            self.session.log("C -> " + line, "DEBUG")
            if (
                cmd in ("PORT", "EPRT", "PASV", "EPSV")
                and self.session.transfer
                and self.data_channel
            ):
                return self.respond("450 Transfer in progress.")
            if (
                cmd in ("STOU", "MFMT")
                or cmd == "SITE"
                and arg.upper().startswith("CHMOD")
            ):
                return self.respond("502 Unsupported.")
            if (
                self.authenticated
                and cmd in ("DELE", "RMD", "XRMD")
                and ("d" if cmd == "DELE" else "x") not in self.rights
            ):
                return self.respond("550 Permission denied.")
            if cmd == "APPE" and "o" not in self.rights:
                return self.respond("550 Overwrite denied.")
            if cmd in ("PASS", "USER") and self.session.transfer:
                return self.respond("450 Transfer pending.")
            if cmd == "USER":
                self.session.user = arg or "-"
            if cmd in ("PORT", "EPRT", "EPSV", "PASV"):
                self.session.op = cmd
            try:
                super().pre_process_command(line, cmd, arg)
            except (OSError, ValueError) as e:
                self.session.log(str(e), "WARN")
                self.respond("550 Operation failed.")

        def respond(self, resp, **kw):
            self.session.log(
                "S -> " + resp, "WARN" if resp.startswith(("4", "5")) else "DEBUG"
            )
            super().respond(resp, **kw)

        def on_login(self, u):
            self.session.log("認証成功")
            self.session.op = "待機"

        def on_login_failed(self, u, p):
            self.session.log("認証失敗", "WARN")

        def log_exception(self, instance):
            self.session.log(
                f"FTP 例外 {sys.exc_info()[0]} errno={getattr(sys.exc_info()[1], 'errno', None)}",
                "ERROR",
            )

        def log(self, msg, *a, **kw):
            if "timeout" in msg.lower() or "timed out" in msg.lower():
                self.session.log(msg, "WARN")

        def logerror(self, msg):
            self.session.log(msg, "ERROR")

        def process_command(self, cmd, *args, **kw):
            t = None
            if cmd in ("STOR", "APPE", "RETR"):
                if self.session.transfer:
                    return self.respond("450 Transfer pending.")
                t = Transfer(
                    self.session, args[0], cmd != "RETR", self._restart_position
                )
                self.session.log(f"TYPE {self._current_type.upper()}", "DEBUG")
            super().process_command(cmd, *args, **kw)
            if (
                t
                and self.session.transfer is t
                and self._last_response[:1] in ("4", "5")
            ):
                t.finish(False)

        def log_transfer(self, cmd, filename, receive, completed, elapsed, bytes):
            t = self.session.transfer
            if t:
                t.count = bytes
                t.finish(completed and not self.session.abort.is_set())

    return Control


def serve_ftp(s, handler):
    loop = IOLoop.factory()
    facade = SimpleNamespace(
        session=s, ip_map=[], socket=s.sock, backlog=5, _accept_new_cons=lambda: True
    )
    try:
        h = handler(s.sock, facade, loop)
        h.handle()
        while not h._closed and not s.abort.is_set():
            loop.loop(timeout=0.1, blocking=False)
            d = getattr(h, "data_channel", None)
            if d and s.transfer:
                s.transfer.count = d.get_transmitted_bytes()
    finally:
        loop.close()
        if s.transfer:
            s.transfer.finish(False)


class Manager:
    def __init__(self, audit):
        self.audit = audit
        self.ids = itertools.count(1)
        self.listeners = {}
        self.sessions = {}
        self.configs = {}
        self.lock = threading.RLock()

    @staticmethod
    def relevant(c, key):
        fields = {"root", "ip", "timeout", "limit"}
        if "TFTP" in key:
            fields.update(("tftp_read", "tftp_write", "tftp_overwrite"))
        else:
            fields.add("users")
            if "SFTP" in key:
                fields.add("host")
            else:
                fields.update(("low", "high", "pasv"))
                if any("FTPS" in p for p in key):
                    fields.update(("cert", "key"))
        return ([c["ports"][p] for p in key], {k: c[k] for k in fields})

    @staticmethod
    def groups(c, wanted):
        groups = {}
        for p in PROTOS:
            if p in wanted:
                groups.setdefault((c["ports"][p], p == "TFTP"), []).append(p)
        for (port, _), group in groups.items():
            if len(group) > 1 and set(group) != set(PROTOS[:2]):
                raise ValueError(f"ポート {port} が重複しています")
        return groups

    def sync(self, c, wanted):
        """Replace only listeners whose active configuration has changed."""
        keys = [tuple(sorted(g)) for g in self.groups(c, wanted).values()]
        with self.lock:
            for key in list(self.listeners):
                if key not in keys or self.relevant(c, key) != self.relevant(
                    self.configs[key], key
                ):
                    self.stop(key[0])
            errors = []
            for key in keys:
                if key in self.listeners:
                    continue
                try:
                    self.start(c, key)
                except Exception as e:
                    errors.append(f"{' / '.join(key)}  {e}")
            if errors:
                raise ValueError("\n".join(errors))

    def start(self, c, names):
        validate(c)
        c = copy.deepcopy(c)
        groups = self.groups(c, names)
        with self.lock:
            for (port, udp), group in groups.items():
                key = tuple(sorted(group))
                if key in self.listeners:
                    continue
                if udp:
                    from tftp_service import listen

                    run = None
                elif "SFTP" in group:
                    from secure import ssh_factory

                    run = ssh_factory(c)
                else:
                    handler = ftp_factory(c, group)

                    def run(s, h=handler):
                        serve_ftp(s, h)

                sock = socket.socket(
                    socket.AF_INET, socket.SOCK_DGRAM if udp else socket.SOCK_STREAM
                )
                try:
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                    sock.bind((c["ip"], port))
                    if not udp:
                        sock.listen(32)
                    sock.settimeout(0.25)
                except OSError as e:
                    sock.close()
                    raise OSError(
                        f'{c["ip"]}:{port} 待受失敗（競合・IP・権限を確認） {e}'
                    ) from e
                self.listeners[key] = sock
                self.configs[key] = c
                for p in key:
                    self.audit.log(
                        p, f'起動 {"UDP" if udp else "TCP"} {c["ip"]}:{port}'
                    )
                threading.Thread(
                    target=listen if udp else self.accept,
                    args=(self, key, sock, c) if udp else (key, sock, run, c),
                    daemon=True,
                ).start()

    def accept(self, key, sock, run, c):
        while True:
            try:
                conn, addr = sock.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            with self.lock:
                if self.listeners.get(key) != sock:
                    conn.close()
                    break
                if len(self.sessions) >= c["limit"]:
                    self.audit.log(key[0], f"接続上限 {addr}", "WARN")
                    conn.close()
                    continue
                s = Session(self, "FTP" if "FTP" in key else key[0], conn, addr)
                s.key = key
                self.sessions[s.sid] = s
                threading.Thread(target=self.client, args=(s, run), daemon=True).start()

    def client(self, s, run):
        s.log(f"接続 {s.addr[0]}:{s.addr[1]}")
        try:
            run(s)
        except Exception as e:
            s.log(f"{type(e).__name__} {e}", "ERROR")
        finally:
            s.sock.close()
            s.log(f"切断 {s.addr}")
            with self.lock:
                self.sessions.pop(s.sid, None)

    def stop(self, proto=None):
        with self.lock:
            for key, sock in list(self.listeners.items()):
                if not proto or proto in key:
                    del self.listeners[key]
                    del self.configs[key]
                    sock.close()
                    for p in key:
                        self.audit.log(p, "停止")
            for s in self.sessions.values():
                if not proto or proto in s.key:
                    s.stop()
