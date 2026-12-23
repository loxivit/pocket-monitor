# Building

## 3DS app
**You need** devkitARM, libctru, and the zlib and mbedtls libraries for 3DS.

**On Windows**
1. Get the graphical installer through https://devkitpro.org/wiki/Getting_Started and tick **3DS Development**.
2. Open the **MSYS** window from Start > devkitPro and run:
   ```
   pacman -S 3ds-dev 3ds-zlib 3ds-mbedtls
   ```
3. A space in the project's path breaks make ("Is a directory. Stop."), so build from a copy. In the same window:
   ```
   cp -r "/c/path to/pocket-monitor/client" /tmp/3dsbuild && cd /tmp/3dsbuild
   make -f Makefile.devkitpro
   ```
   Then copy `3ds-monitor.3dsx` back into `client`. Delete `/tmp/3dsbuild` before the next build.

**On Linux:** devkitPro's pacman (`dkp-pacman -S ...` with the same packages), then
`export DEVKITPRO=/opt/devkitpro DEVKITARM=/opt/devkitpro/devkitARM` and the same `make`.

**Versions that produced the current file:** devkitARM r68 (gcc 16.1.0), libctru 2.7.0, 3ds-zlib 1.3.1,
3ds-mbedtls 2.28.8, 3dstools 1.3.1.

**Check it:** no warnings, and `client/3ds-monitor.3dsx` is about 300 KB. A rebuild may not be byte-identical.
Expect 0 warnings; treat a new one as a problem.

**Install:** copy the `.3dsx` to `sdmc:/3ds/`. `3dslink` can send it over Wi-Fi if the Homebrew Launcher is open with
Y pressed, which saves moving the SD card (untested here).

**Name** is set by `APP_TITLE` and `APP_DESCRIPTION` in `Makefile.devkitpro`. **Pictures, font and icon** (`client/data/`,
`client/icon.png`) come from `python tools/make_screens.py [preview.png]`. Run it before building if you change `art/` or any
`status()` text in `main.c`: it stops if a text doesn't fit, and the preview shows every screen.

## Installer zips
`python tools/build_zips.py` writes `dist/pocket-monitor-windows.zip` (about 610 KB) and `dist/pocket-monitor-linux.zip`
(about 560 KB). It takes everything from the project, so never edit files inside a zip. **If you add a new PC file, add
it to the list at the top of that script.**

## Windows .exe (optional)
`host\build_exe.bat` uses PyInstaller. Little tested, and it doesn't include `glass_tile.png` yet (the deck would fall
back to the old flat tiles). The editor windows don't open from the .exe either: `run_editor` needs Python. Add `--add-data "glass_tile.png;."` and check `glass.HERE` when frozen.

## Linux helper program
`linux/pwstream` is prebuilt (x86-64, built on Ubuntu 24.04). To rebuild, with PipeWire's development files:
```
gcc -O2 linux/src/pwstream.c -o linux/pwstream $(pkg-config --cflags --libs libpipewire-0.3) -lm
```

## Art
Finished images are in `art/`. To change them:
| Script (`art/src/`) | Does | Needs |
|---|---|---|
| `tex.py` | pictures on the 3D model's screens | `cairocffi` |
| `scene.py OUT W H SAMPLES icon|hero` | 3D render | `bpy` (Blender as a Python package, Python 3.13) |
| `composite.py` | text, crops, 16/24/128/256 px icons | `cairocffi`, Pillow, the Poppins font |
| `deck_tile.py tile OUT 512 128` | the stream deck's glass tile | `bpy` |
| `deck_shot.py host OUT.png` | picture of the deck pages | host requirements |

Order: `tex.py`, then `scene.py` into `art/renders/`, then `composite.py`, then `tools/make_screens.py`. Original settings: icon 1024x1024 at 128
samples, hero 1920x960 at 64, 3DS top screen 800x480 at 64. On a 2-core machine without a graphics card all three took
about 10 minutes. `composite.py` was checked to reproduce the current images exactly.
`make_art.py` holds shared drawing code, plus the rejected first draft.
