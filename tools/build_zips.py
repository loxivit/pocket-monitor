"""Build the two installer zips from this project (never edit the zips or copies by hand).

    python tools/build_zips.py [output folder]     default: dist/

Everything comes from host/, linux/, client/, display/ and packaging/, so the zips can't
fall behind the code. Fixes line endings (CRLF for Windows text, LF for Linux) and marks
Linux programs executable, so it works the same on Windows and Linux.
"""
import os
import sys
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.join(ROOT, "dist")
SHARED = ["browser.py", "deck.py", "deckedit.py", "glass.py", "glass_tile.png", "host.py", "logfile.py", "pairing.py", "siteedit.py"]

LEGAL = {"LICENSE.txt": "LICENSE", "THIRD-PARTY.md": "THIRD-PARTY.md"}

WIN = {**LEGAL, "install.bat": "packaging/windows/install.bat",
       "uninstall.bat": "packaging/windows/uninstall.bat",
       "START HERE.txt": "packaging/windows/START HERE.txt",
       "files/make-shortcuts.ps1": "packaging/windows/make-shortcuts.ps1",
       "files/install-driver.ps1": "packaging/windows/install-driver.ps1",
       "files/display/vdd_settings.xml": "display/vdd_settings.xml",
       "files/3ds/3ds-monitor.3dsx": "client/3ds-monitor.3dsx",
       "files/app/pocket-monitor.ico": "art/pocket-monitor.ico",
       **{f"files/app/{f}": f"host/{f}" for f in
          SHARED + ["3DS Monitor.pyw", "media.py", "vdd.py", "fake_client.py", "requirements.txt", "run.bat"]}}

LINUX = {**LEGAL, "install.sh": "packaging/linux/install.sh",
         "START HERE.txt": "packaging/linux/START HERE.txt",
         "3ds/3ds-monitor.3dsx": "client/3ds-monitor.3dsx",
         "app/pocket-monitor.png": "art/tray-128.png",
         "app/src/pwstream.c": "linux/src/pwstream.c",
         **{f"app/{f}": f"host/{f}" for f in SHARED},
         **{f"app/{f}": f"linux/{f}" for f in
            ["3ds-monitor-linux.py", "linux_desktop.py", "linux_tray.py", "pwstream", "requirements-linux.txt"]}}

BINARY = (".png", ".ico", ".3dsx", "pwstream", ".xml")
EXEC = ("install.sh", "pwstream")


def build(name, top, files, crlf):
    os.makedirs(OUT, exist_ok=True)
    path = os.path.join(OUT, name)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for dest, src in files.items():
            with open(os.path.join(ROOT, *src.split("/")), "rb") as f:
                data = f.read()
            if not src.endswith(BINARY):
                data = data.replace(b"\r\n", b"\n")
                if crlf:
                    data = data.replace(b"\n", b"\r\n")
            info = zipfile.ZipInfo.from_file(os.path.join(ROOT, *src.split("/")), f"{top}/{dest}")
            info.compress_type = zipfile.ZIP_DEFLATED
            info.create_system = 3  # Unix, so the permission bits below count
            info.external_attr = (0o100755 if src.endswith(EXEC) else 0o100644) << 16
            z.writestr(info, data)
    print(f"{path}  {os.path.getsize(path) / 1024:.0f} KB, {len(files)} files")


build("pocket-monitor-windows.zip", "Pocket Monitor", WIN, crlf=True)
build("pocket-monitor-linux.zip", "Pocket Monitor Linux", LINUX, crlf=False)
