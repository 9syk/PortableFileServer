"""Run a copy of the packaged GUI with temporary loopback-only settings."""

import ctypes, subprocess, shutil, time, json, socket, sys
from ctypes import wintypes
from pathlib import Path
from test_server import Tests, PROTOS


def close_gui(proc):
    user = ctypes.windll.user32

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def callback(hwnd, _):
        pid = wintypes.DWORD()
        user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value == proc.pid:
            buf = ctypes.create_unicode_buffer(512)
            user.GetWindowTextW(hwnd, buf, len(buf))
            if buf.value == "Portable File Server":
                user.PostMessageW(hwnd, 0x0010, 0, 0)
        return True

    user.EnumWindows(callback, 0)
    try:
        proc.wait(timeout=8)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        raise


def run(source):
    case = Tests()
    case.setUp()
    app = case.root / "移動テスト"
    try:
        shutil.copytree(source, app)
        case.c.update(
            auto=True,
            tftp_write=True,
            level="TRACE",
            enabled=PROTOS,
            root="share",
            logs="logs",
            timeout=20,
        )
        (app / "share").mkdir()
        (app / "settings.json").write_text(json.dumps(case.c), "utf8")
        saved_settings = (app / "settings.json").read_bytes()
        startup = subprocess.STARTUPINFO()
        startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startup.wShowWindow = subprocess.SW_HIDE
        proc = subprocess.Popen(
            [app / "PortableFileServer.exe"], cwd=app, startupinfo=startup
        )
        try:
            for _ in range(100):
                if proc.poll() is not None:
                    raise RuntimeError("unexpected exit")
                try:
                    with socket.create_connection(
                        ("127.0.0.1", case.c["ports"]["SFTP"]), 0.25
                    ):
                        break
                except OSError:
                    time.sleep(0.2)
            else:
                raise RuntimeError("not listening")
            case.ftp()
            case.ftp(active=True)
            case.root = app
            case.m.start = lambda *_: None
            case.test_secure()
            case.test_tftp()
            case.test_tftp_curl()
            print("Packaged FTP, explicit/implicit FTPS, SFTP and TFTP OK")
        finally:
            close_gui(proc)
            log = "".join(p.read_text("utf8") for p in (app / "logs").glob("*"))
            if sys.exc_info()[0]:
                print(log[-1500:])
            else:
                assert "停止" in log and "fixture-secret" not in log
                assert proc.returncode == 0
                assert saved_settings == (app / "settings.json").read_bytes()
                print("shutdown, logs and unchanged JSON OK")
    finally:
        case.tearDown()


if __name__ == "__main__":
    run(
        Path(sys.argv[1])
        if len(sys.argv) > 1
        else sorted(Path("dist").glob("*/PortableFileServer"))[-1]
    )
