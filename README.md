![Pocket Monitor: your 3DS as a real second monitor and stream deck](art/readme-header.png)

Pocket Monitor turns a 3DS into a real extra monitor for your PC. The top screen is a true extended display, so you can
drag windows onto it. The bottom screen is a touchpad or a stream deck. It works on both New and original models.

It needs a 3DS with custom firmware **and** a free app on your PC. Both are in the
[latest release](https://github.com/loxivit/pocket-monitor/releases/latest).

## What you need
- **Any 3DS or 2DS** with [custom firmware](https://3ds.hacks.guide) (Luma3DS) and the Homebrew Launcher.
- **Windows 10 or 11**, or **Linux with KDE Plasma on Wayland** (beta).
- The PC and the 3DS on the same home network. The 3DS only uses 2.4 GHz Wi-Fi; the PC can use a cable.
- About 300 MB of disk space on Windows, plus Python if you don't have it.

| | New 3DS / New 2DS | Original 3DS / 2DS |
|---|---|---|
| Video | H.264, decoded by the console's video chip | MPEG-1, decoded in software; softer picture |
| Speed | 30 fps (60 fps is an option, little tested) | up to 20 fps |

## Install on Windows
1. Download `pocket-monitor-windows.zip` from the release and unzip it.
2. Double-click `install.bat`. It installs Python if needed, the
   [Virtual Display Driver](https://github.com/VirtualDrivers/Virtual-Display-Driver) (this makes the extra monitor), and the app.
   Windows asks for admin once or twice. If the firewall asks about Python, allow it on **Private** networks.
3. Copy the `.3dsx` file to the `3ds` folder on the 3DS's SD card.
4. Open **Pocket Monitor** in the Homebrew Launcher. The PC shows a 4-digit PIN; type it on the 3DS. That's only needed once.
5. In Windows' display settings, choose **Extend these displays**, put the new 800x480 screen next to your main monitor and
   set its scale to 100%.

To remove it, run `uninstall.bat`. The Virtual Display Driver is separate and stays until you uninstall it.

## Install on Linux (beta)
Unzip `pocket-monitor-linux.zip`, open a terminal in the folder and run `bash install.sh`. No admin password is needed.
When KDE asks to share the screen, pick **New Virtual Output** and allow remote control. It has only been tried on one
PC, running Bazzite. More in the zip's `START HERE.txt`.

## Controls
| On the 3DS | Does |
|---|---|
| **R** | switch the bottom screen: touchpad or stream deck |
| Touch (touchpad) | move the mouse on the 3DS screen; hold and move to drag |
| Circle pad | move the mouse anywhere on the PC |
| C-stick (New models) | scroll |
| A / L | left click (hold A to drag) / right click |
| D-pad up, down | scroll |
| D-pad left, right | arrow keys (skip back and forward on YouTube) |
| X / Y / B | video full screen / play or pause / browser back |
| SELECT | pull the window you're using onto the 3DS |
| START | quit |

HOME is switched off while the app runs, because pressing it froze the console. Use START.

## Stream deck
![The deck's main page, Now Playing page and colour picker](art/deck.png)

Open sites on the 3DS screen, control the video in your browser and change only the browser's volume. It uses your default browser.

**Make it yours**
- **Buttons:** right-click the tray icon by the clock and choose **Edit stream deck**. Click a button on the picture to
  change what it does, its name and its icon. Drag it to move it. Buttons can open sites and apps, press shortcuts, control
  the video and switch pages.
- **Just the websites:** **Edit website buttons** is a shorter list of names and addresses.
- **Colours:** on the 3DS, **More** and then **Colors**.
- **By hand:** the deck is a text file (**Edit stream deck file**). All options are at the top of
  [`host/deck.py`](host/deck.py). The first time you save in the editor, your old deck is kept as `deck.backup.json`.

## If the video stutters
It's nearly always the Wi-Fi between the router and the 3DS. Try these in order:
1. Move the 3DS to within a couple of metres of the router. If that helps, the Wi-Fi is the cause.
2. In the router's settings, set the **2.4 GHz** channel to 1, 6 or 11, whichever your neighbours use least, and the width to 20 MHz.
3. Keep the 3DS away from TVs, metal and USB 3 devices.
4. Keep the frame rate at 30.

As an example, changing the channel in one home cut lost test packets from 4-8% to under 1%, and the video went from about
19 to 27-30 pictures a second.

**3DS can't find the PC, or connects to the wrong one?** Put the PC's IP address in a text file on the SD card:
`sdmc:/3ds/3dsmonitor/host.txt`. Without it, the 3DS takes the first PC it finds that runs Pocket Monitor.

## Known issues
- Short hitches now and then, more on weak Wi-Fi. Slight tearing in fast movement, and very fast scenes look blocky.
- **The stream isn't encrypted.** Pairing stops other devices from controlling your PC, but use it on a network you trust.
- Rarely, quitting with START crashes the 3DS (seen twice on one New 3DS, in about 40 quits). Hold the power button to turn it
  off, then on again. If it happens to you, please report it with the newest file from `/luma/dumps/` on the SD card.
- One 3DS at a time. If two are open, they keep disconnecting each other: quit one with START.
- No sound on the 3DS; audio keeps playing on the PC.
- Picture-in-Picture works in Firefox only.
- The click sound on the deck needs the DSP firmware file (`sdmc:/3ds/dspfirm.cdc`). Without it, presses are silent.
- Linux: only KDE Plasma, and KDE may ask to share the screen each time the 3DS connects.
- Linux: Steam's notifications and other older (X11) apps can turn tiny while the 3DS is connected, because KDE scales them for
  the 3DS screen. In System Settings > Display & Monitor, set "Legacy applications (X11)" to "Scaled by the system".

Something else? [Open an issue](https://github.com/loxivit/pocket-monitor/issues).

## Built with AI help
The code, art and documentation were made with a lot of help from Claude, an AI. A person directed it and tested it on real
consoles. Automatic tests cover the PC side with a pretend 3DS; [TESTING.md](docs/TESTING.md) says what has been checked
on real hardware and what hasn't.

## For developers
Run from source on Windows: `pip install -r host/requirements.txt`, install the Virtual Display Driver with
`display/vdd_settings.xml`, then open `host/3DS Monitor.pyw`. Tests: `python tests/run_tests.py`.

[How it works](docs/ARCHITECTURE.md) · [Why it works that way](docs/DECISIONS.md) · [Network messages](PROTOCOL.md) ·
[Building](docs/BUILDING.md) · [Contributing](CONTRIBUTING.md)

## Thanks
- Earlier projects that put a PC screen on a 3DS: [TinyVNC](https://github.com/badda71/TinyVNC),
  [NKStreamer](https://github.com/namkazt/NKStreamer), [PinBox](https://github.com/namkazt/PinBox), RD3DS and 3DS Remote
  Desktop. And [SysMon](https://github.com/Just-a-Spider/SysMon), which shows PC statistics and has a macro pad.
- [Virtual Display Driver](https://github.com/VirtualDrivers/Virtual-Display-Driver),
  [pl_mpeg](https://github.com/phoboslab/pl_mpeg), [devkitPro and libctru](https://github.com/devkitPro/libctru), and everyone
  in [THIRD-PARTY.md](THIRD-PARTY.md).

## License
[GPL-3.0](LICENSE), copyright (C) 2026 loxivit. Not affiliated with or endorsed by Nintendo.
