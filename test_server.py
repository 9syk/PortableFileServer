import unittest, tempfile, ftplib, io, time, socket, hashlib, threading, logging, shutil
from pathlib import Path
from core import defaults, PROTOS, Audit, password, generate, RIGHTS
from servers import Manager

logging.basicConfig(handlers=[logging.NullHandler()])


def port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.share = self.root / "public"
        self.share.mkdir()
        self.c = defaults()
        self.c.update(
            root=str(self.share),
            logs=str(self.root / "logs"),
            ports={p: port() for p in PROTOS},
            timeout=8,
        )
        self.c["users"]["tester"] = dict(
            active=True, hash=password("fixture-secret"), rights="".join(RIGHTS), pub=""
        )
        self.a = Audit(self.c)
        self.m = Manager(self.a)

    def tearDown(self):
        self.m.stop()
        for i in range(100):
            if not self.m.sessions:
                break
            time.sleep(0.05)
        self.a.close()
        self.assertFalse(self.m.sessions)
        self.log = "".join(p.read_text("utf8") for p in (self.root / "logs").glob("*"))
        self.assertNotIn("fixture-secret", self.log)
        self.tmp.cleanup()

    def ftp(self, i=0, active=False):
        with ftplib.FTP(timeout=6) as f:
            f.connect("127.0.0.1", self.c["ports"][PROTOS[i]])
            f.login("tester", "fixture-secret")
            f.set_pasv(not active)
            self.roundtrip(f)

    def roundtrip(self, f):
        data = b"abc" * 7065 + b"!"
        out = io.BytesIO()
        f.storbinary("STOR file.bin", io.BytesIO(data))
        self.assertIn("file.bin", f.nlst())
        f.retrbinary("RETR file.bin", out.write)
        self.assertEqual(
            hashlib.sha256(data).digest(), hashlib.sha256(out.getvalue()).digest()
        )
        f.quit()

    def test_ftp(self):
        self.m.start(self.c, ["FTP"])
        self.ftp()
        self.ftp(active=True)

    def test_sizes(self):
        for i, n in enumerate([0, 1, 100, 1024, 21196, 100000000]):
            self.c["number"] = n
            generate(self.c, threading.Event(), lambda *_: None, True)
            self.assertEqual((self.share / "test.bin").stat().st_size, n)

    def test_secure(self):
        import ssl, paramiko

        self.c["keydir"] = str(self.root / "keys")
        self.m.start(self.c, PROTOS[1:4])

        class Implicit(ftplib.FTP_TLS):
            def getresp(self):
                if not isinstance(self.sock, ssl.SSLSocket):
                    self.sock = self.context.wrap_socket(
                        self.sock, server_hostname=self.host
                    )
                    self.file = self.sock.makefile("r", encoding=self.encoding)
                return super().getresp()

        ctx = ssl.create_default_context(cafile=str(self.root / "keys/server.pem"))
        for i, cls in enumerate([ftplib.FTP_TLS, Implicit], 1):
            for active in [True, False]:
                with cls(context=ctx, timeout=6) as f:
                    f.connect("127.0.0.1", self.c["ports"][PROTOS[i]])
                    f.login("tester", "fixture-secret")
                    f.prot_p()
                    f.set_pasv(not active)
                    self.roundtrip(f)
        with paramiko.Transport(("127.0.0.1", self.c["ports"]["SFTP"])) as t:
            t.connect(username="tester", password="fixture-secret")
            with paramiko.SFTPClient.from_transport(t) as f:
                f.mkdir("sub")
                f.putfo(io.BytesIO(b"abc" * 10000), "sub/a")
                out = io.BytesIO()
                f.getfo("sub/a", out)
                self.assertEqual(out.getvalue(), b"abc" * 10000)
                f.rename("sub/a", "sub/b")
                f.remove("sub/b")
                f.rmdir("sub")

    def test_restrictions(self):
        self.c["users"]["anonymous"] = dict(active=True, rights="lr", hash="", pub="")
        self.m.start(self.c, ["FTP"])
        with ftplib.FTP(timeout=8) as f:
            f.connect("127.0.0.1", self.c["ports"]["FTP"])
            with self.assertRaises(ftplib.error_perm):
                f.login("tester", "wrong-fixture")
            f.login()
            (self.share / "ok").write_bytes(b"abc")
            (self.root / "private").write_bytes(b"x")
            self.assertIn("ok", f.nlst())
            with self.assertRaises(ftplib.error_perm):
                f.delete("ok")
            with self.assertRaises(ftplib.error_perm):
                f.sendcmd("STOR no")
            with self.assertRaises(ftplib.error_perm):
                f.retrbinary("RETR ../private", lambda b: None)
            f.quit()
        self.m.stop()
        time.sleep(0.2)
        log = "".join(p.read_text("utf8") for p in (self.root / "logs").glob("*"))
        for x in ("PASS ********", "S -> 220", "認証失敗", "切断", "接続"):
            self.assertIn(x, log)
        self.assertNotIn("wrong-fixture", log)

    def test_failures(self):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", self.c["ports"]["FTP"]))
            sock.listen()
            with self.assertRaises(OSError):
                self.m.start(self.c, ["FTP"])
        with self.assertRaises(ValueError):
            self.m.start(dict(self.c, root=str(self.root / "missing")), ["FTP"])
        target = self.share / "test.bin"
        target.write_bytes(b"old")
        with self.assertRaises(FileExistsError):
            generate(self.c, threading.Event(), lambda *_: None)
        event = threading.Event()
        with self.assertRaises(InterruptedError):
            generate(dict(self.c, number=3000000), event, lambda *_: event.set(), True)
        with self.assertRaises(OSError):
            generate(
                dict(self.c, number=2**62), threading.Event(), lambda *_: None, True
            )
        self.assertEqual(target.read_bytes(), b"old")
        self.assertEqual(len(list(self.share.iterdir())), 1)

    def test_ssh_key(self):
        import paramiko

        self.c["keydir"] = str(self.root / "keys")
        self.c["level"] = "TRACE"
        key = paramiko.RSAKey.generate(2048)
        self.c["users"]["tester"]["pub"] = f"{key.get_name()} {key.get_base64()}"
        self.m.start(self.c, ["SFTP"])
        for shell in (False, True):
            with paramiko.Transport(("127.0.0.1", self.c["ports"]["SFTP"])) as t:
                t.connect(username="tester", pkey=key)
                if shell:
                    with self.assertRaises(paramiko.SSHException):
                        t.open_session().invoke_shell()
                else:
                    with paramiko.SFTPClient.from_transport(t) as f:
                        f.putfo(io.BytesIO(b"abc"), "a")
                        f.getfo("a", io.BytesIO())
                        with self.assertRaises(OSError):
                            f.stat("../private")
        time.sleep(0.2)
        log = "".join(p.read_text("utf8") for p in (self.root / "logs").glob("*"))
        for x in ("publickey", "READ", "WRITE", "status=0", "transferred=3 B"):
            self.assertIn(x, log)

    def test_shared(self):
        self.c["keydir"] = str(self.root / "keys")
        self.c["ports"][PROTOS[1]] = self.c["ports"]["FTP"]
        self.m.start(self.c, PROTOS[:2])
        self.ftp()
        with ftplib.FTP_TLS(timeout=6) as f:
            f.connect("127.0.0.1", self.c["ports"]["FTP"])
            f.login("tester", "fixture-secret")
            f.prot_p()
            self.roundtrip(f)

    def test_parallel(self):
        from concurrent.futures import ThreadPoolExecutor

        self.m.start(self.c, ["FTP"])

        def task(i):
            with ftplib.FTP(timeout=10) as f:
                f.connect("127.0.0.1", self.c["ports"]["FTP"])
                f.login("tester", "fixture-secret")
                name = f"parallel{i}"
                data = bytes([i]) * 1024 * 1024
                f.storbinary("STOR " + name, io.BytesIO(data))
                out = io.BytesIO()
                f.retrbinary("RETR " + name, out.write, rest=5000)
                self.assertEqual(data[5000:], out.getvalue())
                if i == 0:
                    conn = f.transfercmd("STOR unfinished")
                    conn.sendall(b"a" * 4096)
                    time.sleep(0.2)
                    with self.m.lock:
                        for s in self.m.sessions.values():
                            if s.addr == f.sock.getsockname():
                                s.stop()
                    self.assertEqual(conn.recv(1), b"")
                    conn.close()

        with ThreadPoolExecutor(4) as pool:
            list(pool.map(task, range(4)))
        self.m.stop()
        time.sleep(0.3)
        self.assertFalse(self.m.sessions)
        self.m.start(self.c, ["FTP"])
        log = "".join(p.read_text("utf8") for p in (self.root / "logs").glob("*"))
        self.assertIn("transferred=1043576 B", log)
        self.assertIn("失敗・中断", log)

    def test_large_transfer(self):
        self.m.start(self.c, ["FTP"])
        self.c.update(number=100, unit="MB", mode="ゼロ埋め")
        generate(self.c, threading.Event(), lambda *_: None)
        digest = hashlib.sha256()
        with ftplib.FTP(timeout=20) as f:
            f.connect("127.0.0.1", self.c["ports"]["FTP"])
            f.login("tester", "fixture-secret")
            with (self.share / "test.bin").open("rb") as src:
                f.storbinary("STOR copy", src, 262144, callback=digest.update)
            received = hashlib.sha256()
            f.retrbinary("RETR copy", received.update, 262144)
            self.assertEqual(received.digest(), digest.digest())
            self.assertEqual((self.share / "copy").stat().st_size, 100000000)
            f.quit()

    def test_modes_and_links(self):
        import os
        from core import MODES, allowed, size

        for mode in MODES:
            self.c.update(number=21196, mode=mode, pattern="試験")
            generate(self.c, threading.Event(), lambda *_: None, True)
            data = (self.share / "test.bin").read_bytes()
            self.assertEqual(len(data), 21196)
        self.assertEqual(data, ("試験" * 4000).encode()[:21196])
        for unit, n in zip(
            ["KB", "MB", "GB", "KiB", "MiB", "GiB"],
            [1000, 10**6, 10**9, 1024, 2**20, 2**30],
        ):
            self.assertEqual(size(dict(self.c, unit=unit, number=1)), n)
        outside = self.root / "external"
        outside.write_bytes(b"private")
        os.link(outside, self.share / "alias")
        self.assertFalse(allowed(self.share / "alias", self.share))

    def test_limit(self):
        self.c.update(limit=1)
        self.m.start(self.c, ["FTP"])
        with ftplib.FTP(timeout=5) as f:
            f.connect("127.0.0.1", self.c["ports"]["FTP"])
            with socket.create_connection(
                ("127.0.0.1", self.c["ports"]["FTP"]), 3
            ) as sock:
                self.assertEqual(sock.recv(1), b"")
            f.quit()

    def test_junction(self):
        import _winapi
        from core import allowed

        external = self.root / "outside"
        external.mkdir()
        (external / "test.txt").write_text("private")
        junction = self.share / "linked"
        _winapi.CreateJunction(str(external), str(junction))
        self.assertFalse(allowed(junction / "test.txt", self.share))
        self.m.start(self.c, ["FTP"])
        with ftplib.FTP(timeout=6) as f:
            f.connect("127.0.0.1", self.c["ports"]["FTP"])
            f.login("tester", "fixture-secret")
            self.assertNotIn("linked", f.nlst())
            with self.assertRaises(ftplib.error_perm):
                f.cwd("linked")
            f.quit()

    def test_import(self):
        from secure import create_cert, hostkey
        import ssl

        self.c["keydir"] = str(self.root / "external")
        cert, key = create_cert(self.c)
        fp = hostkey(self.c).fingerprint
        self.c.update(
            cert=str(cert),
            key=str(key),
            host=str(self.root / "external/ssh.key"),
            keydir=str(self.root / "other"),
        )
        self.assertEqual(hostkey(self.c).fingerprint, fp)
        self.c["users"]["anonymous"] = dict(active=True, hash="", pub="", rights="lr")
        self.m.start(self.c, [PROTOS[1], "SFTP"])
        with ftplib.FTP_TLS(
            context=ssl.create_default_context(cafile=str(cert)), timeout=6
        ) as f:
            f.connect("127.0.0.1", self.c["ports"][PROTOS[1]])
            f.login()
            f.prot_p()
            self.assertEqual(f.nlst(), [])
            f.quit()

    def test_tftp(self):
        import tftpy

        self.c.update(tftp_write=True, level="TRACE")
        self.m.start(self.c, ["TFTP"])
        for n, opts in [
            (0, {}),
            (1024, {}),
            (21196, {"blksize": 1468, "tsize": 21196}),
        ]:
            source = self.root / "original"
            dest = self.root / "received"
            source.write_bytes(bytes(i % 256 for i in range(n)))
            name = f"tftp{n}.bin"
            client = tftpy.TftpClient(
                "127.0.0.1", self.c["ports"]["TFTP"], options=opts, flock=False
            )
            client.upload(name, str(source), timeout=2)
            client.options = dict(opts, tsize=0) if opts else {}
            client.download(name, str(dest), timeout=2)
            self.assertEqual(dest.read_bytes(), source.read_bytes())
        time.sleep(0.2)
        log = "".join(p.read_text("utf8") for p in (self.root / "logs").glob("*"))
        for x in [
            "RRQ",
            "WRQ",
            "OACK",
            "transferred=21196 B",
            "ACK block",
            "DATA block",
        ]:
            self.assertIn(x, log)

    def test_tftp_permissions(self):
        self.c["ports"]["TFTP"] = self.c["ports"]["FTP"]
        self.m.start(self.c, ["TFTP", "FTP"])
        target = self.share / "file"
        target.write_bytes(b"abc")
        addr = ("127.0.0.1", self.c["ports"]["TFTP"])

        def request(code, path):
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.settimeout(3)
                sock.sendto(bytes([0, code]) + path + b"\0octet\0", addr)
                return sock.recv(1024)

        self.assertEqual(request(2, b"new")[:4], b"\0\5\0\2")
        self.assertEqual(request(1, b"../hidden")[:4], b"\0\5\0\2")
        self.assertEqual(request(1, b"missing")[:4], b"\0\5\0\1")
        self.m.stop("TFTP")
        self.c["tftp_write"] = True
        self.m.start(self.c, ["TFTP"])
        self.assertEqual(request(2, b"file")[:4], b"\0\5\0\6")
        self.assertEqual(target.read_bytes(), b"abc")
        self.assertEqual(request(2, b"partial")[:4], bytes([0, 4, 0, 0]))
        self.m.stop()
        time.sleep(0.35)
        self.assertEqual(list(self.share.iterdir()), [target])

    def test_tftp_retry(self):
        self.c.update(tftp_write=True, tftp_overwrite=True)
        self.m.start(self.c, ["TFTP"])
        p = self.share / "a"
        p.write_bytes(b"abc")
        addr = ("127.0.0.1", self.c["ports"]["TFTP"])
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.settimeout(4)
            sock.sendto(b"\0\1a\0octet\0", addr)
            data, tid = sock.recvfrom(1024)
            self.assertEqual(data, b"\0\3\0\1abc")
            self.assertEqual(sock.recvfrom(1024), (data, tid))
            sock.sendto(b"\0\4\0\1", tid)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.settimeout(3)
            sock.sendto(b"\0\2a\0octet\0", addr)
            _, tid = sock.recvfrom(1024)
            for i in range(2):
                sock.sendto(b"\0\3\0\1" + b"Z" * 512, tid)
                self.assertEqual(sock.recv(100), b"\0\4\0\1")
            sock.sendto(b"\0\3\0\2!", tid)
            self.assertEqual(sock.recv(100), b"\0\4\0\2")
            self.assertEqual(p.read_bytes(), b"Z" * 512 + b"!")
            sock.sendto(b"\0\3\0\2!", tid)
            self.assertEqual(sock.recv(100), b"\0\4\0\2")

    @unittest.skipUnless(shutil.which("curl.exe"), "curl.exe not available")
    def test_tftp_curl(self):
        import subprocess

        if " tftp " not in subprocess.check_output(
            ["curl.exe", "--version"], text=True
        ):
            self.skipTest("curl without TFTP")
        self.c.update(tftp_write=True, users={})
        self.m.start(self.c, ["TFTP"])
        url = f"tftp://127.0.0.1:{self.c['ports']['TFTP']}/curl.bin"
        cmd = [
            "curl.exe",
            "-q",
            "--noproxy",
            "*",
            "-sS",
            "--max-time",
            "10",
            "--tftp-blksize",
            "1468",
        ]
        original = self.root / "curl-input"
        original.write_bytes(bytes(i % 256 for i in range(21196)))
        subprocess.run(cmd + ["-T", str(original), url], check=True)
        self.assertEqual(subprocess.check_output(cmd + [url]), original.read_bytes())
