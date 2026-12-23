# Decisions, dead ends and bugs already solved

Read the relevant part before changing something that looks strange. "Seen on hardware" means the
owner or the Linux tester saw it on a real device.

## Video
**H.264 with one slice per frame.** The 3DS chip shows a picture after each finished slice, so
several slices would show half-drawn frames. No B-frames: they add delay.

**Rotated on the PC,** so the 3DS needs no per-pixel work.

**Mixing hardware and software decoding on a New 3DS: rejected.** The owner asked. Every frame
depends on the previous one, so both decoders would have to decode everything. The hardware
path is already the fast one.

**TCP, not UDP, for now.** Simpler and reliable. See "The freezes" for why that may change.

**The lag limit** (`has_room`) was added on 20 Dec, after lag grew to 1-1.5 s on slow Wi-Fi. On a
simulated 600 kbps link at 60 fps, average lag went from 1,004-1,565 ms to 34-92 ms.

### Original 3DS video
It has no video chip, so the PC sends MPEG-1 and pl_mpeg decodes it in software. Three problems
that took a while:
- MPEG-1 allows only certain frame rates; 20 isn't one. The stream is *labelled* 25 and sent at 20.
- FFmpeg's MPEG-1 encoder always holds one frame back. `thread_count = 1` alone doesn't fix it. The
  fix: feed every frame twice. The real one comes out at once, and the copy (about 30-130 bytes) is
  marked `show = 0`, decoded to stay in step but not drawn.
- pl_mpeg normally waits for the next frame before finishing this one. Setting
  `buf->has_ended = 1` before decoding makes it finish immediately.

- pl_mpeg drops the end of a picture when under 23 bits are left to read. That end often says "the rest
  didn't change", so old strips stayed on screen for up to 10 s (friend's original 3DS XL, 22 Dec). The PC
  adds three zero bytes to every picture. Reproduced with the real decoder: 415 of 530 pictures wrong before, 0 after.

Keyframes come every 10 s here because big ones caused lag spikes on real hardware. Measured on a
real original 3DS XL: about 48 ms from send to shown.

## The freezes (fixed 21 Dec, see the end of this section)
**Symptom, 20 Dec, New 3DS:** the picture stops for about a second, several times every five
seconds. The log's worst lag sits at 900-1,000 ms.

**Established from the logs:**
- Not bandwidth: it ran cleanly at 1.2-1.5 Mbps for a minute at a time, and still froze when the
  stream was only 150-400 kbps.
- Not the PC: capture, scaling and encoding take about 1 ms.
- The 1,000 ms ceiling is our own: `has_room` writes pictures off after 1 s. Real stalls may be longer.
- **21 Dec, current version:** still freezing, worst lag 907-977 ms in 21 of 27 readings at only
  22-674 kbps. Change made: pictures stop counting toward the limit after 0.3 s instead of 1 s, so the PC
  keeps sending after a loss (which also lets TCP resend fast); lag is now measured up to 5 s. If worst lag
  falls to about 300 ms, the lag limit's silence was the cause. If it shows stalls of 1 s or more, suspect
  the 3DS's Wi-Fi sleeping. Note: a lost *reply from the 3DS* can also cause a freeze here, because TCP holds
  later replies behind it while the PC waits. Rollback: git tag `v-2026-12-21-handover`.
- **Result, 21 Dec 17:15-17:27 (owner's New 3DS, same Wi-Fi):** fixed. 0 of 113 readings near 1 s; worst
  lag 462 ms, typical average 15-25 ms, 27-30 fps at about 1.4 Mbps (30 fps setting), also fine at 60 fps.
  Owner: "much smoother", "maybe a little choppy". The cause was the lag limit going silent for 1 s after a
  loss. UDP is not needed for 1.0.
  Remaining small hitches (300-460 ms, a few per minute) are not explained yet.
- **Side effect found and fixed the same day:** with only the 0.3 s rule, a simulated 300 kbps link built up over
  2 s of lag (0.35 s with the old 1 s rule). Hence the second cap in `has_room`: 2 x the limit in any second.
- **21 Dec 17:41-17:47, with adaptive quality, 60 fps setting:** no freezes; during steady video 1.9% of pictures
  skipped, worst lag 419 ms. A 30 fps video got only about 720 kbps, because the encoder splits the bitrate over 60
  pictures a second. The 30 fps setting gave the same kind of use about 1,400 kbps.
- **21 Dec 19:57, "very choppy the whole time":** 13.7 fps, worst lag typically 403 ms, 84% of the time at half speed; same at
  18:08-18:19. Pings looked fine. Stalls of 340-530 ms fit Windows' 300 ms minimum wait before resending a lost packet.
  The adaptive quality took them for a slow link and halved the speed, which doesn't help. Now it only steps down when
  the *middle* picture of that second is late (`Quality.LATE`). Simulated: 17.6 -> 23.6 fps with stalls, unchanged on slow links.
  Also new: `T_FILL`, up to 5 empty messages while a picture is late, meant to trigger a quick resend, and the log now says
  `resent N bytes, M slow` (M = times the 300 ms timer ran out). *Whether the fillers help is unproven until a log from the
  real 3DS shows it:* a loss can't be simulated here. Rollback: tag `v-2026-12-21-audit-fixes`.
- **21 Dec 20:06, with that change:** full speed kept, but still 18.6 fps and "still feels bad". Packet loss is now measured:
  about 1.1% of the video was resent. Test packets from the PC, 40 s: router 0% lost, 3DS 4-8% lost at every size, middle
  5-8 ms, worst 450-500 ms. So the loss is on the Wi-Fi between router and 3DS (the 3DS may also ignore some test packets).
  **`T_FILL` didn't help** (typical worst lag 405 ms, 402 before): remove it with the next change. Next: same test next to the
  router; if loss is common in other homes too, UDP with our own resending (planned for 1.1).
- **21 Dec 20:20-20:28, solved by the Wi-Fi:** next to the router 0-0.5% lost and 29-30 fps. Back in the usual spot after moving
  the router's 2.4 GHz to channel 6: 0-0.3% lost, 27-30 fps, a few 320-435 ms hitches; the owner calls it good enough. Data
  was still resent next to the router without stalls, so single lost packets aren't the whole cause; short losses of
  signal fit better, and UDP would help less with those. `T_FILL` stays in: no proof that it helps or hurts.
- **libx264 ignores live bitrate changes** if its cap is given in `x264-params`; it must be `maxrate`/`bufsize`.
- Changing router settings on 20 Dec showed no difference in that evening's log. (Which settings
  were actually changed is unknown.)

**Best theory, unproven:** a Wi-Fi packet is lost, TCP holds everything behind it, and because the
lag limit then stops sending, nothing prompts a quick resend, so TCP waits for its slow timer.
**Rival theory:** the 3DS's Wi-Fi sleeps for a moment to save power. UDP fixes the first, not the second.

**A wrong turn:** lost acknowledgements were blamed first. They can't be the cause, because each ACK
carries a running total. A change to accept missing ACKs sooner was tested, made no difference
(210 vs 244 ms worst case) and was dropped.

**21 Dec, 16:29-16:31:** 27.6-30 fps with no sign of freezes. That was the *old* PC app, which has no
lag limit and doesn't log lag. It hints that the lag limit is part of the problem, or that Wi-Fi was
simply better. **Next step: a log from the current version playing video for a few minutes.**

`netstat -s -p tcp` counts every connection on the PC, including a VPN, so it needs a before and after
reading. Better: have the app log its own connection's resend count (Windows `SIO_TCP_INFO`, Linux
`TCP_INFO`). Not built yet.

## 3DS app
**HOME is disabled** (`aptSetHomeAllowed(false)`). Pressing it while streaming froze the whole
console (seen on hardware). Shutting down the decoder first was tried and didn't help. The owner
chose to lock it. START quits.

**Dropping packets when the send buffer is full is deliberate:** it keeps touch responsive.

**Tearing.** `wait_for_swap()` stops the next picture being drawn over the one on screen; the owner saw it get better,
not disappear. Ruled out on 21 Dec: the libx264 video (pictures slid sideways, encoded and decoded, had no old
columns). Not ruled out: the MVD chip saying "done" before its last pixels are written. libctru's own example notes
that you'd normally decode into a separate buffer and copy it to the screen. Untried; screen capture is untested too.
**Tried and dropped (tag `v-2026-12-21-tearing-test`):** marker pixels to catch the chip finishing late. On the real 3DS
nearly every picture timed out (81 early, 1235 late, 1280 stuck), the dots were visible and it ran much worse. Either the
chip never overwrites them, or it takes over 5 ms, or the memory cache interferes; the test can't tell which.

**Even spacing (21 Dec).** The owner compared test modes on a real New 3DS: waiting one more screen refresh was "clearly better",
"almost like a higher frame rate". At up to 30 fps the 3DS now takes two refreshes per picture. A simulation with uneven
Wi-Fi gave 99% evenly spaced pictures instead of 69%, for about 35 ms more lag. Not at 60 fps: it would halve the rate, and
pictures are already even there. The PC says which with the FPS message (0x09). Tried and dropped: a wait that catches up
(back to 69%), and 3 pictures on the way at 30 fps (`very_slow_wifi` failed). Bad Wi-Fi spoils any such comparison: ping the
3DS first (380-450 ms was bad, 7 ms was fine).
The owner's first check of the finished version (18:40) didn't count: the PC app hadn't been restarted, so no FPS message
was sent and even spacing was off. He still saw "long vertical tears", "like rectangles or lines", when a video's camera
swayed sideways. Compression blocks were checked as the cause: a simulated sway through libx264 showed no lines at block
edges. The `superfast` preset replaced `ultrafast` that evening: 1-2.7 dB better for the same data, about 0.3 ms more time, still one
slice per picture and Baseline. In a fast camera sway, superfast at 1,500 kbps matched ultrafast at 2,500. With even spacing
running, the owner says it looks better, but very fast camera movement still showed compression.
With `superfast` the owner found it "a bit stuttery". Cause not proven: the log shows more short rough patches (8 of 51 video
readings, against 3 of 37 before), but outside them skipping was about the same (5.5% against 4.7%). Allowing 3 pictures on
the way at 30 fps was tried again, with a cap that keeps `very_slow_wifi` passing: on simulated uneven Wi-Fi it skipped as
much (2.2% against 2.4%, rougher 13.0% against 13.3%) and added 25-40 ms of lag. Dropped.
The owner then ran both settings back to back (18:58, about 30 s of video each): `superfast` was "much much smoother".
The `ultrafast` run had 4 rough readings of 6, the `superfast` run 0 of 6, so `superfast` stays. The runs were short and the
Wi-Fi varies, so this shows `superfast` doesn't have to stutter, not that it cures stutter.

**The tap that wakes the bottom screen is swallowed,** so it doesn't also press something.

**`T_HELD` exists** so A can be held to drag. A PC app that gets it switches from "A = click" to
press and release. Older 3DS apps never send it and still work.

**Status texts over artwork (21 Dec).** libctru's console paints solid boxes behind its letters, so `main.c` draws text
itself from a small font picture. The font is Aileron (CC0, confirmed on dotcolon.net; comes with Pillow), not the 3DS's own: no Nintendo fonts.
`consoleInit` stays only because it sets the bottom screen up the way that is known to work on real hardware.

## Windows app
**The virtual display is switched with scheduled tasks** because it needs admin rights and the app
must not run as admin: browser windows it opened would be admin windows too.

**dxcam can lose the screen** (admin prompt, lock screen, display change) and never recovers by itself.
On 20 Dec it failed 163 times in 33 s. Now it's rebuilt every third error, and after 15 it switches to
the slower mss capture. Recovery after Win+L confirmed 21 Dec.

**dxcam is pinned to 0.3.0** because `_dxcam_refresh` uses its private internals to notice a monitor that
appeared after start-up. If you upgrade it, retest that.

**Edge opened instead of Firefox:** the registry's `UserChoice` was stale. The app now asks Windows
(`AssocQueryStringW`), and in the fallback reads `UserChoiceLatest` before `UserChoice`. The log should
say `browser: default browser is firefox.exe`; seen working on 20 Dec at 21:09.

**Media controls only touch browsers,** never Spotify and the like. No fallback to "whatever is playing".

**Picture-in-Picture is Firefox-only.** Chrome-family browsers have no keyboard shortcut for it. The
pop-out goes to the screen the video came from, which the owner specifically asked for.

**Keys need names:** PiP first failed because `]` wasn't in the key table. Punctuation is there now.

### The "deck doesn't respond" bug, 21 Dec
Video worked but taps did nothing. The PC was running `builds\2026-12-20-glass-deck`, a copy from before
pairing existed. It never logs the 3DS in, so the 3DS stays silent. Reproduced with that exact copy.
Likely route: that version's setup wrote the "Start with Windows" entry with its own path, and a restart
launched it.
Fixes: the tray repairs that entry at start (`repair_autostart`), the log prints `running from ...`, and the
3DS shows "The PC is running an OLD version". **How to spot it:** log lines with no "3DS shown+ack".

### Whole-project audit, 21 Dec
Each was reproduced before fixing, and has a test unless noted:
- **PIN guessing:** 3 tries per connection meant endless tries by reconnecting (got in after 5 s on one PC). Wrong PINs now
  count for all connections together. While someone is guessing, a new 3DS can't pair either; paired ones aren't affected.
- **Connecting twice quickly** crashed the PC side until restart. `Connecting` in `host.py` now stands in for a session
  that is still starting, with the same `kill()` and `done`, so replace, stop and forget all work on it.
- **Admin tasks ran `vdd.py`,** which any program could edit to get admin rights. They then ran `pnputil.exe` (replaced on
  22 Dec, see "Screen stays off after a restart"), so they also no
  longer depend on where the app is. Older tasks are replaced at the next start (one admin prompt).
- **Installer** (pieces tried in a scratch folder, no automatic test): backs up other virtual display settings, and waits
  until a running copy is closed.

### Display driver install, 22 Dec
- **Found on the first clean PC:** `winget install VirtualDrivers.Virtual-Display-Driver` only unpacks a control app
  ("portable (zip)"); it never installs the driver. It looked fine here because the driver was already installed by hand.
- **Now:** `packaging/windows/install-driver.ps1` downloads the project's signed driver-only zip (fixed version and SHA-256),
  writes our settings first (the driver reads them when it starts), then adds the device. To update the driver, change the
  address and SHA-256 together.
- We don't mark the publisher as trusted silently, so Windows asks "Would you like to install this device software?".
- The Visual C++ package is no longer installed: neither the driver nor our Python packages need it.
- The app now says so in a message when the driver is missing; before, only the log did. Its search asks for "Virtual Display
  Driver", because Parsec's "Virtual Display Adapter" matched the old one.

### Choosing Extend, 22 Dec
- On the first clean PC Windows didn't extend onto the new screen, so the 3DS stayed without a picture until Win+P, Extend.
  If the screen isn't in use 3 s after switching it on, the app now chooses Extend (`vdd.extend`), once per connection.
- Only when Windows lists our driver's screen, so a missing driver never rearranges the user's own monitors. Not done for
  the setting "Don't touch it".

### Screen stays off after a restart, 22 Dec
- **Found on the second PC:** restart Windows while the 3DS screen is off, and `pnputil /enable-device` can't turn it on again
  ("The device is not connected", 1167). `/scan-devices` and `/deviceid` don't help. `Enable-PnpDevice` does. Shutting down
  normally (Fast Startup) doesn't cause it.
- **So the tasks run PowerShell, as SYSTEM.** With the user's own account, PowerShell would also load what any program can put
  in that user's settings, with admin rights and no prompt. People logged in at the PC may start the tasks, not change them.
- `schtasks /run` and `pnputil` both say "success" when nothing happened, so `vdd.set_enabled` now waits until Windows lists
  the screen (or no longer does), and otherwise reports an error.
- Older tasks are replaced at the next start (one admin prompt).

### The driver installer opened PowerShell without end, 23 Dec
- **Reported by a user of 1.0.0:** at the driver step, PowerShell windows kept opening until the memory was full.
- **Cause:** `install-driver.ps1` asked whether it was admin by the group's English name, `Administrators`. Windows translates
  that name (German: `Administratoren`), so there the answer was always no, and it opened itself again as admin, without end.
- **Now:** it asks by the group's fixed ID, which works in every language, and `-Elevated` makes it open itself only once whatever
  the answer. Test: `driver_installer_asks_once`. Not yet run on a Windows in another language, and the user's language isn't known.

### Windows 10 needs an older display driver, 22 Dec
- **Found by a friend on Windows 10:** everything installed, but Windows had only one screen ("Your PC can't project").
  The driver project's issue 486 describes it: Windows 10 rejects this driver when its version number is 21 or higher. Theirs is
  26.12.3.103; their release 24.12.24 is 11.30.4.434 and works there, according to two people in that issue.
- `install-driver.ps1` picks by Windows build (below 22000 = Windows 10), and replaces a too-new driver there. Windows says such
  a driver "works", so `-Check` also looks at its version. Windows 11 keeps 26.12.3, the one we tested.

### The app follows the 3DS screen's position, 22 Dec
- **Symptom (friend's Windows 10 PC):** good picture, but no mouse pointer on the 3DS, and YouTube opened on the main screen.
  Capture finds the screen by size; pointer, touch and browser windows need its position, which was read only at connect.
- `Session.watchdog` now looks once a second (0.4 ms) and updates the shared `mon`. That the screen moved on that PC is
  the likely cause, not proven: we have no log from it yet. The log now says "the 3DS screen moved to".

### Desktop button, 22 Dec
- **Windows 10 (friend's PC):** the second Win+D didn't bring the windows back; on Windows 11 it does. Why is unknown (no log).
  The app now remembers which windows were open and shows those Windows left minimised. The log then says "brought them back".
- **KDE (friend's PC):** after the second press the last typed key kept repeating. We sent Meta+D as keys just as KDE gave the text
  window the keyboard back; that this caused it is likely, not proven. Now it's KDE's own "Show Desktop" command (kglobalaccel),
  with no keys. Keys are only the fallback.

### Two copies on Linux, 22 Dec
A friend's log had "the server stopped unexpectedly" 42 times: a second copy was open and couldn't get the port, while the first kept
streaming. The Linux app had no "already running" check, and the installer started the new copy beside the old one. Now a lock
file (`~/.config/3ds-monitor/lock`) refuses the second copy and the installer waits until the old one is closed.

The fixes above for friends' PCs (Windows 10 pointer and YouTube, the Desktop button on both systems) and the Steam setting below were
reported working on their PCs on 23 Dec.

### Steam's notifications shrink on KDE, 22 Dec
KWin gives every X11 app the largest scale of all screens (`Workspace::updateXwaylandScale`), so our 240% screen changes Steam on
every screen. Steam's notifications don't scale themselves, so they come out at 1/2.4 size. Workaround: KDE's "Scaled by the
system" setting. The app doesn't set it: it changes all of someone's X11 apps, and would stay changed after a crash.

### Stream deck editor, 21 Dec
- **A program of its own,** not a window inside the tray app: tkinter leftovers get cleaned up on whichever thread is
  running ("main thread is not in main loop"), which can take down the tray app and the stream. The website editor moved too.
- **Shortcuts are ticked, not only recorded:** Windows itself reacts to Win+D or Alt+Tab before a window can see them.
- Saving keeps the colours on disk (they're picked on the 3DS) and asks first if the file changed meanwhile.
- Left out: moving a button to another page, renaming pages, icons taken from apps.

### Second audit, 21 Dec
All have tests. Not tried on the real thing: a laptop on battery, a PC with admin prompts off, KDE.
- **Display tasks and batteries:** `schtasks /create` makes tasks that don't start on battery and can't change that, so
  `create_tasks` sets it with PowerShell. Not through an XML file: another program could change it before we read it.
  Older tasks still count as usable, so saying no to the new admin prompt breaks nothing.
- **Admin prompts off (or the built-in Administrator):** restarting as a normal user gives another admin copy, forever.
  `can_drop_admin()` asks Windows first; without a normal-user mode the app runs as admin.
- **No SO_REUSEADDR on Windows:** there it lets two copies share the port. Quick restarts work without it (tried).
- **`find_monitor` closes mss:** each look leaked 2 drawing handles, and Windows allows 10,000 (failed after 5,001 looks).
- **SELECT uses the calls that don't wait,** because a hung program froze the thread that hears the 3DS.
- **Linux, Cancel in KDE's popup:** the next connection asks again. The 3DS reconnects by itself, so the popup keeps
  coming back until it's allowed, streaming is turned off, or START is pressed on the 3DS.

**From the audit of 22 Dec:**
- **The website editor changes only website buttons.** It used to rebuild the whole Sites page, so other buttons there, or
  a page the user had named `sites`, disappeared.
- **Titles:** Segoe UI has no Japanese, Korean, Chinese or emoji, so `_readable` picks a Windows font that does. Characters
  that font lacks, and an emoji in a normal title, are left out: a box looks broken. Linux asks `fc-match`, since every system keeps its fonts elsewhere.
- **The extra screen is switched off at start** if it's on: after a power cut nobody else does it.
- **Restarting without admin goes through the Start menu shortcut.** Explorer can't pass arguments, and for a `.pyw` file
  Windows picks its own Python, without our packages.
- **`uninstall.bat` asks for admin last,** only for the scheduled tasks. Asked first with another account's password, it
  cleaned that account's folders. It says `cmd.exe`, because other tools can put a file named `cmd` on the PATH.
- **Left for 1.1:** two 3DS on one PC keep replacing each other (a fix touches the login code; the README says one at a
  time), a login in progress survives a settings change, Pull window doesn't check for the desktop, large photos as icons
  are read again at every redraw.
- **The .exe build was removed:** it lacked the glass tile and couldn't open the editors.

## Linux
Built for the tester's machine: Bazzite 45, KDE Plasma 6.8 on Wayland, NVIDIA, Brave as a Flatpak,
system Python 3.15.
- **Private Python 3.13 through uv.** Chosen because the video packages were built for 3.13 and the tester's 3.15 was very new. uv's build is forced
  (`--python-preference only-managed`) because it includes tkinter for the site editor.
- **dbus-next needs a patch on 3.15:** `typing.no_type_check_decorator` was removed. It's in `linux_desktop.py`.
- **`kscreen-doctor` splits on dots** and the virtual screen's name contains dots, so it's addressed by uuid or
  number.
- **pwstream asks only for plain memory buffers.** That works on NVIDIA without GPU-specific code.
- **Black screen on reconnect** (seen on hardware): KDE sometimes never starts the stream. The app now closes
  the share and tries again, up to 3 times. *Not yet confirmed on the real machine.*
- KDE's virtual screen is always 1920x1080. `krfb-virtualmonitor` might allow a true 800x480 (Medium, untried).

**Working rule for the Linux tester:** one thing to run, one file to send back. Never ask for several rounds of
tests.

## Design
Style: Frutiger Aero, glossy glass. The first 2D drafts looked flat and "AI-made" (owner's words), so the art was
redone as real 3D renders in Blender. The hero image shows a window being dragged from a monitor onto the 3DS,
because that explains the product. Text on images was checked for contrast (at least 4.5 to 1).
Bubbles behind the deck were tried and removed: at 320x240 they looked like dust.

## Prior projects (for the README and launch post)
Searched on 21 Dec, not exhaustively:
- **TinyVNC, NKStreamer, PinBox, RD3DS, 3DS Remote Desktop:** show an *existing* PC screen on a 3DS. NKStreamer also
  had a circle-pad mouse.
- **SysMon 3DS:** PC statistics, macro pad and gamepad, with experimental screen *mirroring*. The closest relative.

No earlier project was found that adds a true *extra* monitor, though people asked for one (the RD3DS thread on
GBAtemp, and a Tom's Hardware thread). Safe wording: "a true extended monitor, with a built-in stream deck, on both
New and original models." Credit the projects above.
