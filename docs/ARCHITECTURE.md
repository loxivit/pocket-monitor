# How it works

## The path of one picture (Windows + New 3DS)
1. **Virtual display.** The Virtual Display Driver adds an 800x480 monitor to Windows.
2. **Capture** (`host.py`): dxcam asks Windows every 2 ms "anything new?". Backup: mss (GDI).
3. **Shrink and rotate:** to 400x240 (800x240 in wide mode), drawn with the mouse cursor, then
   rotated 90 degrees clockwise, because 3DS framebuffers are stored sideways.
4. **Encode:** H.264 Baseline with libx264 through PyAV. Default 30 fps, 1,500 kbps.
5. **Send:** one packet per H.264 unit over TCP.
6. **Decode** (`main.c`): the New 3DS's video chip (MVD) writes straight into the top screen's
   framebuffer. The CPU never touches pixels.
7. **Acknowledge:** the 3DS reports each shown picture, which gives the PC its lag numbers.

Nothing is sent while the screen is still, except one picture a second to stay alive. "1.0 fps"
in the log just means a still screen.

Input goes the other way: touches, buttons and sticks arrive as small packets and become
Windows mouse and keyboard events. **The PC draws the stream deck** and sends it as a picture; the
3DS only shows it and reports taps. That's why deck features need no new `.3dsx`.

## PC files (`host/`)
**`host.py`**, the core (about 1,700 lines). Top to bottom:
- Windows input: `mouse_move`, `mouse_rel`, `mouse_button`, `send_chord`, `wheel_units`, plus
  do-nothing versions off Windows. With `M3DS_LINUX=1`, `linux_desktop.py` supplies them.
- `parse_keys`, `launch`, `run_action`: deck action text to action. `DeckServices` connects the
  deck to media, browser and keys.
- `InputMapper`: touch = exact position on the 3DS monitor; circle pad = relative movement over
  the whole PC; A = held button; C-stick = scroll. Speed curve constants sit just above it.
- `MssSource`, `DxcamSource`, `TestPatternSource`, `make_source`: capture.
- `CursorOverlay`: draws the Windows cursor, which capture doesn't include.
- `Encoder` (H.264) and `Mpeg1Encoder` (original 3DS).
- `Session`: one connected 3DS. Threads: `run` (capture, encode, send), `reader` (input),
  `deck_pusher` (draw deck), `watchdog` (5 s of silence = drop).
- `Server`: accepts connections, logs in, swaps sessions, turns the display on and off,
  remembers bottom-screen mode and page (`state.json`).
- `DEFAULTS`: every setting. `main()`: command-line version.

**`3DS Monitor.pyw`**: tray app. Settings, menu, PIN and battery notifications, restarts a dead
server, one-time admin setup, "Start with Windows" and its self-repair.

**`pairing.py`**: PIN and key login; pauses pairing after 3 wrong PINs. **`vdd.py`**: switches the virtual
display through two scheduled tasks (Windows' own PowerShell command, as SYSTEM), so the app needs admin only once, and
checks that the screen really switched.
**`logfile.py`**: the log file; removes IP addresses and the user's folder name (Linux too).

**`deck.py`**: the stream deck. The comment at the top documents `deck.json`, all icons and all
actions. `Deck.render_image()` draws the page; `Deck.touch()` handles taps. Built-in special pages:
`colors` (colour picker) and `player` (Now Playing).

**`glass.py`**: the glass look. `glass_tile.png` is one neutral tile rendered in 3D; `glass_tile()`
stretches it without distorting the corners and tints it. If the picture is missing it falls back to
the old drawn tile. Results are cached.

**`browser.py`**: finds the default browser, opens sites on the 3DS screen, sends keys to the
video's window, places Picture-in-Picture, downloads site icons. Works with Firefox-family and
Chrome-family browsers. Some names still say "firefox" from before that.

**`media.py`**: play/pause, seek, now playing (Windows media sessions, browsers only) and
browser-only volume (Windows mixer through pycaw). One background thread owns all of it.

**`deckedit.py`**: the "Edit stream deck" window (tkinter), used on both systems. The top half works on the deck
without a window (`describe`, `changed`), so it can be tested. **`siteedit.py`**: the shorter "Edit website buttons"
window. The tray runs each as its own program through `run_editor` and allows one at a time.

**`fake_client.py`**: a pretend 3DS for testing. See TESTING.md.

## 3DS files (`client/source/`)
- **`main.c`**: find the PC, connect, log in, receive, decode, show, send input. One main loop,
  no threads. Input is read about 60 times a second whatever the video does.
- **`old3ds.c`**: software MPEG-1 decoding for the original 3DS. Also builds on a PC for tests.
- **`pl_mpeg.h`**: third-party decoder (MIT, phoboslab). Don't edit it.

`old_model = !is_new` picks the video path at start-up, and the PC learns it at login.

## Linux files (`linux/`), KDE Plasma on Wayland
- **`linux_desktop.py`** replaces everything Windows-specific:
  - Screen: KDE's screen-sharing portal creates a virtual screen, always 1920x1080. It's scaled to
    240% with `kscreen-doctor` so text is readable, then shrunk to 800x480.
  - Input goes through the same portal; keys are translated from Windows codes to Linux codes.
  - Moving windows: small KWin scripts. Media: MPRIS. Browser volume: `pactl`.
  - All D-Bus work runs on one background loop.
- **`pwstream`** (`src/pwstream.c`): a small C program that receives the screen from PipeWire,
  shrinks it, and writes raw frames to the host.
- **`linux_tray.py`**: tray icon and menu written directly in D-Bus, so nothing extra (such as GTK
  for pystray) has to be installed.
- **`3ds-monitor-linux.py`**: the launcher. `--console` shows messages in a terminal.

In the installed app, `host/` and `linux/` files sit together in one folder.

## Where settings live
| | Windows | Linux |
|---|---|---|
| Settings, deck, pairing, log | `%APPDATA%\3DS Monitor\` | `~/.config/3ds-monitor/` |
| Installed by the installer | `%LOCALAPPDATA%\Programs\3DS Monitor\` | `~/.local/share/3ds-monitor/` |
| Virtual display settings | `C:\VirtualDisplayDriver\vdd_settings.xml` | none |

3DS SD card, `sdmc:/3ds/3dsmonitor/`: `device.bin`, `keys.bin`, optional `host.txt`.

**Windows also holds:** Run key value `3DS Monitor`; scheduled tasks `3DS Monitor - display on` and
`3DS Monitor - display off`; mutex `Local\3DSMonitorTray`.

## Lag control
`Session.has_room()` allows only `max(2, fps // 20)` unacknowledged pictures. If the 3DS falls
behind, new pictures are skipped, so what arrives is always recent. Keyframes ignore the limit.
A picture unacknowledged for over 0.3 s stops counting (it was 1 s until 21 Dec, see DECISIONS.md,
"The freezes"); its lag is still measured for up to 5 s. At most twice the limit may be unanswered within
any one second, or very slow links build up lag. "skipped N" in the log counts pictures never sent.

`Quality` (H.264 only) steps the bitrate down to 65%, then 40%, then halves the frame rate, when over a
fifth of the pictures are skipped two seconds in a row. After 5 clean seconds it steps back up; if that
fails, it waits longer each time (up to 60 s). The log prints `quality: ...` on each change.
