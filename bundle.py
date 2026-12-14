"""Build in a fresh staging directory so user files never enter the archive."""

import importlib.metadata as md
import shutil, subprocess, sys, platform
from pathlib import Path
from datetime import datetime

assert platform.machine().upper() in ("AMD64", "X86_64") and sys.maxsize > 2**32
base = Path(__file__).resolve().parent
stage = base / "dist" / datetime.now().strftime("%Y%m%d-%H%M%S")
name = "PortableFileServer"
target = stage / name
hooks = base / "build" / "hooks"
hooks.mkdir(parents=True, exist_ok=True)
(hooks / "hook-paramiko.py").write_text(
    "module_collection_mode = 'py'\n", encoding="utf8"
)
subprocess.run(
    [
        sys.executable,
        "-m",
        "PyInstaller",
        "--windowed",
        "--onedir",
        "--noupx",
        "--name",
        name,
        "--additional-hooks-dir",
        str(hooks),
        "--distpath",
        str(stage),
        "--log-level",
        "WARN",
        "main.py",
    ],
    check=True,
)
lic = target / "licenses"
lic.mkdir()
for requirement in Path("requirements.txt").read_text("ascii").splitlines():
    d = md.distribution(requirement.split("==")[0])
    for f in d.files or []:
        if any(
            x in f.name.lower() for x in ("license", "copying", "notice")
        ) and ".dist-info/" in str(f):
            dest = lic / d.name / f.name
            dest.parent.mkdir(exist_ok=True)
            shutil.copyfile(d.locate_file(f), dest)
shutil.copyfile(Path(sys.base_prefix) / "LICENSE.txt", lic / "Python.txt")
shutil.copyfile(Path(sys.base_prefix) / "tcl/tk8.6/license.terms", lic / "Tk.txt")
for p in [base / n for n in ("README.md", "DESIGN.md", "TESTS.md", "LIBRARIES.md")]:
    shutil.copyfile(p, target / p.name)
print(shutil.make_archive(str(stage / (name + "-win-x64")), "zip", stage, name))
