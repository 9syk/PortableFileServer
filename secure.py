import os, threading, time, ipaddress, functools, base64, errno
from datetime import datetime, timezone, timedelta
from pathlib import Path
import paramiko as pm
from paramiko.sftp import (
    CMD_NAMES,
    CMD_STATUS,
    CMD_READ,
    CMD_WRITE,
    CMD_OPEN,
    CMD_OPENDIR,
    CMD_EXTENDED,
)
from OpenSSL import SSL
from pyftpdlib.handlers import TLS_FTPHandler
from cryptography import x509
from cryptography.hazmat.primitives import serialization as ser, hashes
from cryptography.hazmat.primitives.asymmetric import ec, ed25519
from core import local, virtual, allowed
from servers import Transfer


def keys(c):
    p = local(c.get("keydir", "keys"))
    p.mkdir(exist_ok=True, parents=True)
    return p


def create_cert(c):
    d = keys(c)
    cert = d / "server.pem"
    key = d / "server.key"
    if cert.exists() or key.exists():
        if not (cert.exists() and key.exists()):
            raise ValueError("自動生成の証明書または秘密鍵がありません")
    else:
        k = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name(
            [x509.NameAttribute(x509.NameOID.COMMON_NAME, "Portable File Server")]
        )
        now = datetime.now(timezone.utc)
        san = [
            x509.DNSName("localhost"),
            x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
        ]
        if c["ip"] not in ("0.0.0.0", "127.0.0.1"):
            san.append(x509.IPAddress(ipaddress.ip_address(c["ip"])))
        crt = (
            x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(name)
            .serial_number(x509.random_serial_number())
            .public_key(k.public_key())
            .not_valid_before(now - timedelta(minutes=5))
            .not_valid_after(now + timedelta(days=365))
            .add_extension(x509.SubjectAlternativeName(san), False)
            .sign(k, hashes.SHA256())
        )
        with key.open("xb") as out:
            out.write(
                k.private_bytes(
                    ser.Encoding.PEM, ser.PrivateFormat.PKCS8, ser.NoEncryption()
                )
            )
        with cert.open("xb") as out:
            out.write(crt.public_bytes(ser.Encoding.PEM))
    return cert, key


def certificate(c):
    if bool(c["cert"]) != bool(c["key"]):
        raise ValueError("証明書と秘密鍵を両方指定してください")
    return (local(c["cert"]), local(c["key"])) if c["cert"] else create_cert(c)


def tls_base(c):
    cert, key = certificate(c)
    ctx = SSL.Context(SSL.TLS_SERVER_METHOD)
    ctx.set_min_proto_version(SSL.TLS1_2_VERSION)
    ctx.use_certificate_chain_file(str(cert))
    ctx.use_privatekey(ser.load_pem_private_key(key.read_bytes(), None))
    ctx.check_privatekey()

    class TLS(TLS_FTPHandler):
        ssl_context = ctx

    return TLS


def hostkey(c):
    path = local(c["host"]) if c["host"] else keys(c) / "ssh.key"
    if not c["host"] and not path.exists():
        k = ed25519.Ed25519PrivateKey.generate()
        with path.open("xb") as out:
            out.write(
                k.private_bytes(
                    ser.Encoding.PEM, ser.PrivateFormat.OpenSSH, ser.NoEncryption()
                )
            )
    return pm.PKey.from_path(path)


def fingerprints(c):
    cert, _ = certificate(c)
    fp = (
        x509.load_pem_x509_certificate(cert.read_bytes())
        .fingerprint(hashes.SHA256())
        .hex(":")
    )
    return f"TLS SHA-256\n{fp}\nSSH {hostkey(c).fingerprint}"


def public(s):
    name, data, *_ = s.split()
    return pm.PKey.from_type_string(name, base64.b64decode(data, validate=True))


class Gate(pm.ServerInterface):
    def __init__(self, c, s):
        self.c = c
        self.s = s
        self.used = False
        self.started = False
        self.done = threading.Event()
        self.last = time.monotonic()

    def get_allowed_auths(self, username):
        return "publickey,password"

    def decision(self, u, ok, method):
        self.s.user = u
        self.s.log(
            f"SSH {method} " + ("認証照合成功" if ok else "認証失敗"),
            "INFO" if ok else "WARN",
        )
        return pm.AUTH_SUCCESSFUL if ok else pm.AUTH_FAILED

    def check_auth_password(self, username, password):
        from core import auth

        return self.decision(
            username,
            username != "anonymous" and auth(self.c, username, password),
            "password",
        )

    def check_auth_publickey(self, username, key):
        u = self.c["users"].get(username, {})
        return self.decision(
            username,
            username != "anonymous"
            and u.get("active")
            and u.get("pub")
            and public(u["pub"]) == key,
            "publickey",
        )

    def check_channel_request(self, kind, chanid):
        if kind == "session" and not self.used:
            self.used = True
            return pm.OPEN_SUCCEEDED
        return pm.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED

    def check_channel_subsystem_request(self, channel, name):
        if name != "sftp" or self.started:
            return False
        self.started = True
        return super().check_channel_subsystem_request(channel, name)


def guarded(fn):
    @functools.wraps(fn)
    def run(self, *args):
        try:
            return fn(self, *args)
        except (OSError, ValueError) as e:
            self.s.log(f"{fn.__name__} {e}", "WARN")
            if isinstance(self, Handle):
                self.failed = True
            if isinstance(e, PermissionError):
                return pm.SFTP_PERMISSION_DENIED
            return pm.SFTPServer.convert_errno(getattr(e, "errno", errno.EINVAL))

    return run


class Handle(pm.SFTPHandle):
    def __init__(self, fs, path, fd, flags, read, write):
        super().__init__(flags)
        self.s = fs.s
        self.fs = fs
        self.path = path
        self.file = os.fdopen(
            fd, "r+b" if read and write else "wb" if write else "rb", buffering=0
        )
        self.canread = read
        self.canwrite = write
        self.failed = False
        self.transfers = {}
        self.s.log(f"OPEN {path} flags={flags}")

    def count(self, up, n, offset):
        if up not in self.transfers:
            self.transfers[up] = Transfer(self.s, self.path, up, offset)
        t = self.transfers[up]
        t.count += n
        self.s.transfer = t
        self.s.log(
            f'{"WRITE" if up else "READ"} {self.path} offset={offset} bytes={n}',
            "TRACE",
        )

    @guarded
    def read(self, offset, length):
        if not self.canread:
            raise PermissionError()
        self.file.seek(offset)
        b = self.file.read(min(length, 1024 * 1024))
        self.count(False, len(b), offset)
        return b

    @guarded
    def write(self, offset, data):
        if not self.canwrite:
            raise PermissionError()
        self.file.seek(offset)
        n = self.file.write(data)
        self.count(True, n, offset)
        if n != len(data):
            raise OSError("書き込み不足")
        return pm.SFTP_OK

    @guarded
    def stat(self):
        return pm.SFTPAttributes.from_stat(os.fstat(self.file.fileno()))

    def close(self):
        if self.file.closed:
            return
        self.file.close()
        if not self.transfers:
            self.count(self.canwrite, 0, 0)
        for t in self.transfers.values():
            t.finish(not (self.failed or self.fs.ended or self.s.abort.is_set()))
        self.s.log(f"CLOSE {self.path}")


class FS(pm.SFTPServerInterface):
    def __init__(self, server):
        super().__init__(server)
        self.gate = server
        self.s = server.s
        self.ended = False
        self.root = local(server.c["root"])
        self.r = server.c["users"][self.s.user]["rights"]

    def session_started(self):
        self.s.log("SFTP 開始")
        self.s.op = "待機"

    def session_ended(self):
        self.s.log("SFTP 終了")
        self.ended = True

    def path(self, path, perm="", modify=False):
        if perm and perm not in self.r:
            raise PermissionError("権限がありません")
        p = virtual(self.root, path)
        if modify and p == self.root.absolute():
            raise PermissionError("ルートは変更できません")
        self.s.log(str(p), "DEBUG")
        return p

    @guarded
    def list_folder(self, path):
        result = []
        for p in self.path(path, "l").iterdir():
            if len(result) >= 20000:
                raise OSError("一覧の上限を超えました")
            if allowed(p, self.root):
                result.append(pm.SFTPAttributes.from_stat(p.stat(), p.name))
        return result

    @guarded
    def stat(self, path):
        return pm.SFTPAttributes.from_stat(self.path(path).stat())

    lstat = stat

    @guarded
    def open(self, path, flags, attr):
        write = bool(flags & (os.O_WRONLY | os.O_RDWR))
        read = not flags & os.O_WRONLY
        if flags & os.O_RDWR and flags & os.O_WRONLY:
            raise PermissionError()
        if not write and flags & (os.O_TRUNC | os.O_APPEND | os.O_CREAT):
            raise PermissionError()
        if read and "r" not in self.r:
            raise PermissionError()
        p = self.path(path, "w" if write else "r", write)
        if write and "o" not in self.r:
            if not flags & os.O_CREAT:
                raise PermissionError()
            flags |= os.O_EXCL
        fd = os.open(p, flags | os.O_BINARY)
        return Handle(self, p, fd, flags, read, write)

    @guarded
    def remove(self, path):
        self.path(path, "d", True).unlink()
        return pm.SFTP_OK

    @guarded
    def mkdir(self, path, attr):
        self.path(path, "m", True).mkdir()
        return pm.SFTP_OK

    @guarded
    def rmdir(self, path):
        self.path(path, "x", True).rmdir()
        return pm.SFTP_OK

    @guarded
    def rename(self, oldpath, newpath):
        self.path(oldpath, "f", True).rename(self.path(newpath, "f", True))
        return pm.SFTP_OK


class AuditSFTP(pm.SFTPServer):
    level = "DEBUG"

    def _process(self, t, request_number, msg):
        self.server.gate.last = time.monotonic()
        self.level = "TRACE" if t in (CMD_READ, CMD_WRITE) else "DEBUG"
        self.server.s.log(f"#{request_number} {CMD_NAMES.get(t,t)}", self.level)
        if t == CMD_OPENDIR and len(self.folder_table) >= 2:
            return self._send_status(request_number, pm.SFTP_FAILURE)
        if t == CMD_EXTENDED or (
            t in (CMD_OPEN, CMD_OPENDIR)
            and len(self.file_table) + len(self.folder_table) >= 32
        ):
            return self._send_status(request_number, pm.SFTP_OP_UNSUPPORTED)
        return super()._process(t, request_number, msg)

    def _response(self, request_number, t, *args):
        self.server.s.log(
            f"#{request_number} {CMD_NAMES.get(t,t)} status={args[0] if t==CMD_STATUS else 0}",
            self.level,
        )
        return super()._response(request_number, t, *args)

    def finish_subsystem(self):
        try:
            super().finish_subsystem()
        finally:
            self.server.gate.done.set()


def ssh_factory(c):
    key = hostkey(c)

    def serve(s):
        gate = Gate(c, s)
        t = pm.Transport(s.sock)
        try:
            t.add_server_key(key)
            t.set_subsystem_handler("sftp", AuditSFTP, FS)
            ready = threading.Event()
            t.start_server(event=ready, server=gate)
            channel = None
            reported = False
            while t.is_active() and not s.abort.is_set():
                if time.monotonic() - gate.last > c["timeout"]:
                    s.log("SSH タイムアウト", "WARN")
                    break
                if ready.is_set() and not reported:
                    s.log(
                        f"SSH ハンドシェイク成功 {t.remote_cipher} / {t.local_cipher}"
                    )
                    reported = True
                if channel is None:
                    channel = t.accept(0.1)
                elif channel.closed or gate.done.wait(0.1):
                    break
            exc = t.get_exception()
            if exc and not isinstance(exc, EOFError):
                s.log(f"SSH 障害 {type(exc).__name__}", "WARN")
            if not reported:
                s.log("SSH ハンドシェイク未完了", "WARN")
        finally:
            t.close()
            if gate.started:
                gate.done.wait(3)

    return serve
