"""Exercise Tk callbacks with isolated settings on a Windows desktop."""

import tempfile, unittest
from pathlib import Path
from unittest.mock import patch
import main, core


class Gui(unittest.TestCase):
    def test_large_file_confirmation(self):
        import time

        with tempfile.TemporaryDirectory() as folder, patch.object(
            main, "HOME", Path(folder)
        ), patch.object(core, "HOME", Path(folder)), patch.object(
            main, "generate", return_value="生成成功"
        ) as generate, patch.object(main.messagebox, "askyesno") as confirm:
            w = main.tk.Tk()
            w.withdraw()
            a = main.App(w)
            target = Path(folder) / "share/test.bin"
            try:
                for number, unit, warning, accept in [
                    (4_999_999_999, "B", False, False),
                    (5_000_000_000, "B", True, False),
                    (5_000_000_001, "B", True, False),
                    (5000, "MB", True, False),
                    (5, "GB", True, True),
                    (4, "GiB", False, False),
                    (5, "GiB", True, False),
                ]:
                    with self.subTest(number=number, unit=unit):
                        confirm.reset_mock()
                        generate.reset_mock()
                        confirm.return_value = accept
                        a.v["number"].set(str(number))
                        a.v["unit"].set(unit)
                        a.make()
                        deadline = time.monotonic() + 3
                        while a.generating and time.monotonic() < deadline:
                            w.update()
                            time.sleep(0.01)
                        self.assertFalse(a.generating)
                        if warning:
                            confirm.assert_called_once()
                            self.assertEqual(confirm.call_args.kwargs["default"], "no")
                            self.assertIn(str(target), confirm.call_args.args[1])
                        else:
                            confirm.assert_not_called()
                        self.assertEqual(generate.call_count, int(not warning or accept))
                        self.assertFalse(target.exists())
                target.write_bytes(b"old")
                confirm.reset_mock()
                confirm.side_effect = [True, False]
                a.make()
                self.assertEqual(confirm.call_count, 2)
                self.assertEqual(confirm.call_args.args[0], "上書き確認")
                generate.assert_not_called()
                self.assertEqual(target.read_bytes(), b"old")
            finally:
                a.quit()
                w.mainloop()

    def test_gui(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(
            main, "HOME", Path(folder)
        ), patch.object(core, "HOME", Path(folder)), patch.object(
            main.messagebox, "showerror", side_effect=AssertionError
        ):
            w = main.tk.Tk()
            w.withdraw()
            legacy = core.defaults()
            for k in ("tftp_read", "tftp_write", "tftp_overwrite"):
                legacy.pop(k)
            legacy["ports"].pop("TFTP")
            legacy["ports"]["FTP"] = 2121
            (Path(folder) / "share").mkdir()
            core.save(legacy)
            a = main.App(w)
            self.assertEqual(a.port["TFTP"].get(), "69")
            self.assertFalse(a.enabled["TFTP"].get())
            self.assertEqual(a.port["FTP"].get(), "2121")
            self.assertFalse(a.v["tftp_write"].get())
            w.update_idletasks()
            for tab in a.nb.tabs():
                a.nb.select(tab)
                w.update_idletasks()
                print(
                    a.nb.tab(tab, "text"),
                    w.nametowidget(tab).winfo_reqwidth(),
                    w.nametowidget(tab).winfo_reqheight(),
                )
            a.uname.set("tester")
            a.pw.set("gui-fixture")
            a.register()
            self.assertEqual(
                (Path(folder) / "settings.json").read_text("utf8"),
                core.json.dumps(legacy, ensure_ascii=False, indent=2),
            )
            existing = Path(folder) / "share/test.bin"
            existing.write_bytes(b"old")
            with patch.object(
                main.messagebox, "askyesno", return_value=False
            ) as confirm:
                a.make()
                confirm.assert_called_once()
                self.assertEqual(existing.read_bytes(), b"old")
            with patch.object(main.messagebox, "askyesno", return_value=True):
                a.make()

            def wait():
                if a.generating:
                    w.after(100, wait)
                else:
                    a.quit()

            w.after(200, wait)
            w.mainloop()
            self.assertEqual((Path(folder) / "share/test.bin").stat().st_size, 21196)

    def test_file_list(self):
        import time

        with tempfile.TemporaryDirectory() as folder, patch.object(
            main, "HOME", Path(folder)
        ), patch.object(core, "HOME", Path(folder)):
            w = main.tk.Tk()
            w.withdraw()
            app = main.App(w)
            try:
                share = Path(folder) / "share"
                nested = share / "sub"
                nested.mkdir()
                name = "試験 001.config.bin"
                (nested / name).write_bytes(b"hello")
                (share / "0001").touch()
                (share / ".pfs-incomplete").touch()
                home = app.nb.nametowidget(app.nb.tabs()[0])
                row = next(
                    r
                    for r in home.winfo_children()
                    if any(
                        isinstance(b, main.ttk.Button)
                        and b.cget("text") == "ファイル一覧"
                        for b in r.winfo_children()
                    )
                )
                buttons = [
                    b for b in row.pack_slaves() if isinstance(b, main.ttk.Button)
                ]
                self.assertEqual(
                    [b.cget("text") for b in buttons], ["ファイル一覧", "参照", "開く"]
                )
                buttons[0].invoke()
                files = app.file_list
                files.attributes("-alpha", 0)

                def wait():
                    deadline = time.monotonic() + 5
                    while files.timer and time.monotonic() < deadline:
                        w.update()
                        time.sleep(0.01)
                    w.update()
                    self.assertIsNone(files.timer)

                wait()
                self.assertEqual(list(files.names.values()), ["0001"])
                files.recursive.set(True)
                buttons[0].invoke()
                self.assertIs(app.file_list, files)
                wait()
                self.assertCountEqual(files.names.values(), ["0001", name])
                tree = files.tree

                def click(item, column="file"):
                    x, y, width, height = tree.bbox(item, column)
                    tree.event_generate("<ButtonPress-1>", x=x + 10, y=y + height // 2)
                    tree.event_generate(
                        "<ButtonRelease-1>", x=x + 10, y=y + height // 2
                    )
                    w.update()

                # Do not replace the desktop clipboard during the test suite.
                with patch.object(w, "clipboard_clear") as clear, patch.object(
                    w, "clipboard_append"
                ) as copy:
                    for row, expected in files.names.items():
                        click(row)
                        click(row)
                        copy.assert_called_with(expected)
                        click(row, "folder")
                        copy.assert_called_with(
                            "sub/" + name if expected == name else "0001"
                        )
                    tree.event_generate("<ButtonRelease-1>", x=20, y=5)
                    self.assertEqual(copy.call_count, 6)
                    self.assertEqual(clear.call_count, 6)
                app.v["root"].set("empty")
                files.refresh()
                wait()
                self.assertIn("読み込めません", files.status.cget("text"))
                (Path(folder) / "empty").mkdir()
                files.refresh()
                wait()
                self.assertIn("ありません", files.status.cget("text"))
                files.destroy()
                app.v["root"].set("share")
                app.show_files()
                self.assertIsNot(files, app.file_list)
                app.file_list.destroy()
            finally:
                app.quit()
                w.mainloop()

    def test_live_settings(self):
        import ftplib, json, time
        from test_server import port

        with tempfile.TemporaryDirectory() as folder, patch.object(
            main, "HOME", Path(folder)
        ), patch.object(core, "HOME", Path(folder)):
            w = main.tk.Tk()
            w.withdraw()
            a = main.App(w)
            errors = []
            a.error = lambda e: errors.append(str(e))

            def settle():
                deadline = time.monotonic() + 6
                w.update()
                while (
                    a.busy or a.change_timer or a.m.sessions
                ) and time.monotonic() < deadline:
                    time.sleep(0.01)
                    w.update()
                self.assertFalse(a.busy or a.change_timer or a.m.sessions)
                self.assertFalse(errors)

            path = Path(folder) / "settings.json"
            try:
                self.assertEqual(
                    [a.protocol_tabs.tab(i, "text") for i in a.protocol_tabs.tabs()],
                    ["FTP", "FTPS", "SFTP", "TFTP"],
                )
                a.uname.set("tester")
                a.pw.set("temporary-password")
                a.register()
                a.toggle_button.invoke()
                self.assertTrue(all(x.get() for x in a.right.values()))
                a.toggle_button.invoke()
                self.assertEqual(a.users["tester"]["rights"], "")
                a.toggle_button.invoke()
                a.port["FTP"].set(str(port()))
                a.port["TFTP"].set(str(port()))
                a.enabled["TFTP"].set(True)
                a.v["level"].set("TRACE")
                self.assertEqual(a.audit.c["level"], "TRACE")
                a.launch()
                settle()
                self.assertEqual(set(a.m.listeners), {("FTP",), ("TFTP",)})
                udp = a.m.listeners[("TFTP",)]
                old = a.m.listeners[("FTP",)]
                a.port["FTP"].set("70000")
                settle()
                self.assertIs(a.m.listeners[("FTP",)], old)
                self.assertIn("未反映", a.warning.cget("text"))
                new_port = port()
                a.port["FTP"].set(str(new_port))
                settle()
                self.assertEqual(old.fileno(), -1)
                self.assertIs(a.m.listeners[("TFTP",)], udp)
                with ftplib.FTP(timeout=5) as client:
                    client.connect("127.0.0.1", new_port)
                    client.login("tester", "temporary-password")
                    client.quit()
                settle()
                self.assertFalse(path.exists())
                a.save_button.invoke()
                original = path.read_bytes()
                self.assertNotIn(b"temporary-password", original)
                data = json.loads(original)
                self.assertEqual(data["ports"]["FTP"], new_port)
                self.assertEqual(data["enabled"], ["FTP", "TFTP"])
                a.enabled["FTP"].set(False)
                a.port["Explicit FTPS"].set(str(new_port))
                a.launch("Explicit FTPS")
                settle()
                self.assertIn(("Explicit FTPS", "FTP"), a.m.listeners)
                a.stop("Explicit FTPS")
                settle()
                self.assertIn(("FTP",), a.m.listeners)
                self.assertIs(a.m.listeners[("TFTP",)], udp)
                a.toggle_button.invoke()
                settle()
                with ftplib.FTP(timeout=5) as client:
                    client.connect("127.0.0.1", new_port)
                    client.login("tester", "temporary-password")
                    with self.assertRaises(ftplib.error_perm):
                        client.sendcmd("NLST")
                    client.quit()
                a.stop()
                settle()
                self.assertFalse(a.m.listeners)
                with patch.object(main.messagebox, "askyesno", return_value=True):
                    a.reset()
                self.assertEqual(path.read_bytes(), original)
            finally:
                a.quit()
                w.mainloop()
            self.assertEqual(path.read_bytes(), original)
            w = main.tk.Tk()
            w.withdraw()
            a = main.App(w)
            try:
                self.assertTrue(a.enabled["FTP"].get())
                self.assertEqual(a.port["FTP"].get(), str(new_port))
                self.assertEqual(a.users["tester"]["rights"], "".join(core.RIGHTS))
                a.v["level"].set("WARN")
            finally:
                a.quit()
                w.mainloop()
            self.assertEqual(path.read_bytes(), original)
