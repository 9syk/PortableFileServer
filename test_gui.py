"""Exercise Tk callbacks with isolated settings on a Windows desktop."""

import tempfile, unittest
from pathlib import Path
from unittest.mock import patch
import main, core


class Gui(unittest.TestCase):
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
            self.assertNotIn(
                "gui-fixture", (Path(folder) / "settings.json").read_text("utf8")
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

                def click(item):
                    x, y, width, height = tree.bbox(item, "file")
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
                    tree.event_generate("<ButtonRelease-1>", x=20, y=5)
                    self.assertEqual(copy.call_count, 4)
                    self.assertEqual(clear.call_count, 4)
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
                app.closing = True
                w.mainloop()
