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
