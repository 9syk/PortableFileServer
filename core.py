import hashlib, hmac, os, sys, stat, re, threading, queue, time, shutil, tempfile, json, ipaddress
from pathlib import Path
from datetime import datetime

HOME = (
    Path(sys.executable if getattr(sys, "frozen", False) else __file__).resolve().parent
)
LEVELS = ["TRACE", "DEBUG", "INFO", "WARN", "ERROR"]
PROTOS = ["FTP", "Explicit FTPS", "Implicit FTPS", "SFTP", "TFTP"]
RIGHTS = dict(
    l="一覧",
    r="ダウンロード",
    w="アップロード",
    o="上書き",
    d="ファイル削除",
    f="名前変更",
    m="フォルダ作成",
    x="フォルダ削除",
)
UNITS = dict(B=1, KB=1000, MB=10**6, GB=10**9, KiB=1024, MiB=2**20, GiB=2**30)
MODES = ["ランダムバイナリ", "ランダム英数字", "ゼロ埋め", "文字列の繰り返し"]


def defaults():
    return dict(
        root="share",
        ip="127.0.0.1",
        ports=dict(zip(PROTOS, [21, 21, 990, 22, 69])),
        tftp_read=True,
        tftp_write=False,
        tftp_overwrite=False,
        enabled=["FTP"],
        low=50000,
        high=50100,
        pasv="",
        limit=16,
        timeout=300,
        cert="",
        key="",
        host="",
        users={},
        logs="logs",
        level="DEBUG",
        auto=False,
        save=True,
        geometry="1100x765",
        name="test.bin",
        number="21196",
        unit="B",
        mode=MODES[0],
        pattern="ABC",
        dest="",
        digest=True,
        scroll=True,
    )


def local(s):
    return HOME / s


def save(c):
    tmp = HOME / "settings.tmp"
    tmp.write_text(json.dumps(c, ensure_ascii=False, indent=2), "utf8")
    tmp.replace(HOME / "settings.json")


def password(p, salt=None):
    salt = salt or os.urandom(16).hex()
    return (
        salt
        + ":"
        + hashlib.pbkdf2_hmac("sha256", p.encode(), bytes.fromhex(salt), 600000).hex()
    )


def auth(c, name, p):
    u = c["users"].get(name, {})
    return u.get("active") and (
        name == "anonymous"
        or bool(
            p
            and u["hash"]
            and hmac.compare_digest(u["hash"], password(p, u["hash"].split(":")[0]))
        )
    )


def valid_name(n):
    if (
        not n
        or n.endswith((".", " "))
        or re.search(r'[<>:"/\\|?*\x00-\x1f]', n)
        or os.path.isreserved(n)
        or n.lower().startswith(".pfs-")
    ):
        raise PermissionError("使用できない名前です")


def check(path, root):
    root = Path(os.path.abspath(root))
    path = Path(os.path.abspath(path))
    if not path.is_relative_to(root):
        raise PermissionError("公開範囲外です")
    p = root
    for name in ("", *path.relative_to(root).parts):
        if name:
            valid_name(name)
        p = p / name
        try:
            st = p.lstat()
        except FileNotFoundError:
            continue
        if getattr(st, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT or (
            not stat.S_ISDIR(st.st_mode) and st.st_nlink > 1
        ):
            raise PermissionError("リンクは禁止です")
    if not path.resolve().is_relative_to(root.resolve()):
        raise PermissionError("公開範囲外です")
    return path


def virtual(root, path):
    parts = []
    for n in path.replace("\\", "/").split("/"):
        if n in ("", "."):
            continue
        if n == "..":
            if not parts:
                raise PermissionError("公開範囲外です")
            parts.pop()
        else:
            valid_name(n)
            parts.append(n)
    return check(Path(root).joinpath(*parts), root)


def allowed(path, root):
    try:
        check(path, root)
        return True
    except (OSError, ValueError):
        return False


def validate(c):
    root = local(c["root"])
    if not root.is_dir():
        raise ValueError("公開フォルダが存在しません")
    check(root, root)
    for private in (HOME / "keys", HOME / "_internal", local(c["logs"])):
        if root.resolve().is_relative_to(private.resolve()):
            raise ValueError("公開フォルダを鍵・内部ファイル・ログの下に配置できません")
    for p in [
        HOME,
        local(c["logs"]),
        HOME / "keys",
        *[local(c[k]) for k in ("cert", "key", "host") if c[k]],
    ]:
        if p.resolve().is_relative_to(root.resolve()):
            raise ValueError("公開フォルダにアプリ・鍵・ログを含めないでください")
    try:
        ipaddress.IPv4Address(c["ip"])
        if c["pasv"]:
            ipaddress.IPv4Address(c["pasv"])
    except ValueError as e:
        raise ValueError("待受 IP と通知 IP は IPv4 アドレスで指定してください") from e
    if not 1 <= c["limit"] <= 128 or not 1 <= c["timeout"] <= 86400:
        raise ValueError("接続数は1～128、タイムアウトは1～86400秒です")
    if not 1 <= c["low"] <= c["high"] <= 65535 or any(
        not 1 <= p <= 65535 for p in c["ports"].values()
    ):
        raise ValueError("ポート番号または範囲が不正です")


def size(c):
    if not str(c["number"]).isdecimal() or len(str(c["number"])) > 19:
        raise ValueError("サイズには0以上の整数を指定してください")
    n = int(c["number"]) * UNITS[c["unit"]]
    if not 0 <= n < 2**63:
        raise ValueError("サイズが範囲外です")
    return n


def generate(c, cancel, progress, overwrite=False):
    n = size(c)
    valid_name(c["name"])
    folder = local(c["dest"] or c["root"])
    target = folder / c["name"]
    if target.exists() and not overwrite:
        raise FileExistsError("同名ファイルがあります")
    if shutil.disk_usage(folder).free < n:
        raise OSError("保存先の空き容量が不足しています")
    start = time.monotonic()
    sha = hashlib.sha256() if c["digest"] else None
    mode = MODES.index(c["mode"])
    block = 2**20
    table = bytes(
        b"0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"[i % 62]
        for i in range(256)
    )
    if mode == 3:
        b = c["pattern"].encode()
        if not b:
            raise ValueError("繰り返す文字列を指定してください")
        buf = b * max(1, block // len(b))
        block = len(buf)
    else:
        buf = bytes(block)
    tmp = None
    done = 0
    try:
        with tempfile.NamedTemporaryFile(
            dir=folder, prefix=".pfs-", delete=False
        ) as out:
            tmp = Path(out.name)
            while done < n:
                if cancel.is_set():
                    raise InterruptedError("生成をキャンセルしました")
                k = min(n - done, block)
                data = os.urandom(k) if mode < 2 else buf[:k]
                if mode == 1:
                    data = data.translate(table)
                done += out.write(data)
                if sha:
                    sha.update(data)
                progress(done, n)
        actual = tmp.stat().st_size
        if actual != n:
            raise OSError(f"サイズ不一致 実測 {actual} B")
        if cancel.is_set():
            raise InterruptedError("生成をキャンセルしました")
        if overwrite:
            tmp.replace(target)
        else:
            tmp.rename(target)
        tmp = None
        return f'生成成功 {target}\n指定 {n} B / 実測 {actual} B / {time.monotonic()-start:.3f} 秒\nSHA-256 {sha.hexdigest() if sha else "無効"}'
    finally:
        if tmp:
            tmp.unlink(missing_ok=True)


def stamp():
    return datetime.now().astimezone().isoformat(" ", timespec="milliseconds")


class Audit:
    def __init__(self, c):
        self.c = c
        self.ui = queue.Queue(3000)
        self.disk = queue.Queue(12000)
        self.lost = [0, 0]
        self.error = ""
        self.worker = threading.Thread(target=self.write, daemon=True)
        self.worker.start()

    def log(self, proto, msg, level="INFO", sid="-", user="-"):
        if LEVELS.index(level) < LEVELS.index(self.c["level"]):
            return
        line = f"{stamp()} [{level}] [{proto}] [Session:{sid}] [{user[:100]}] {str(msg)[:2048]}"
        line = re.sub(r"[\x00-\x1f\x7f]", " ", line)
        event = (level, proto, sid, line)
        for i, q in enumerate((self.ui, self.disk)):
            if i and not self.c["save"]:
                continue
            try:
                q.put_nowait(event if not i else (local(self.c["logs"]), line))
            except queue.Full:
                self.lost[i] += 1

    def write(self):
        f = None
        path = None
        try:
            while True:
                item = self.disk.get()
                if item is None:
                    break
                folder, line = item
                try:
                    nextpath = folder / (line[:10] + ".log")
                    if path != nextpath or not f or f.closed:
                        if f:
                            f.close()
                        folder.mkdir(parents=True, exist_ok=True)
                        f = nextpath.open("a", encoding="utf8", buffering=1)
                        path = nextpath
                    f.write(line + "\n")
                except (OSError, ValueError, UnicodeError) as e:
                    self.lost[1] += 1
                    self.error = str(e)
        finally:
            if f:
                f.close()

    def close(self):
        self.disk.put(None)
        self.worker.join()
