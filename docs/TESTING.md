# Testing

## The one command
```
python tests/run_tests.py
```
51 tests, about 95 seconds. A fake 3DS really connects, logs in, decodes video and presses things.

| Test | Proves |
|---|---|
| `stream_new_3ds`, `stream_original_3ds` | Video decodes with no errors at the right speed |
| `pairing`, `wrong_pin`, `old_app_refused` | Only paired consoles get in |
| `pin_guessing_is_blocked`, `wrong_key_is_refused` | PINs can't be guessed by reconnecting; the key check really checks |
| `reconnect_while_connecting`, `stop_while_connecting`, `forget_disconnects` | A 3DS that is still connecting can be replaced or stopped; Forget disconnects |
| `colours_keep_file_edits`, `log_is_private`, `display_tasks` | Hand edits survive; no private data in the log; admin tasks run only Windows' own program, and a switch that didn't happen is noticed |
| `login_before_hello` | The 3DS won't mistake a current PC for an old one |
| `deck`, `deck_pages_render` | Taps run the right action once; every page draws |
| `stick`, `mouse_button_released_on_disconnect` | Circle pad, drag, scroll; no stuck button |
| `silent_3ds_is_dropped`, `slow_wifi_keeps_lag_low` | Sleep and slow Wi-Fi are handled |
| `very_slow_wifi`, `quality_steps` | Quality drops on bad Wi-Fi, comes back, and lag doesn't build up |
| `lost_packets_keep_full_speed` | Short Wi-Fi stalls don't halve the frame rate |
| `3ds_texts_fit` | Every message in the 3DS app fits on its screen (`tools/make_screens.py --check`) |
| `autostart_repair` | "Start with Windows" gets pointed back at the right copy |
| `admin_only_pc`, `second_copy_is_refused` | With admin prompts off the app opens instead of restarting forever; two copies can't share the port |
| `looking_for_the_screen_leaks_nothing`, `pulling_a_frozen_window_does_not_block`, `offline_log_stays_short` | Long waits, hung programs and no network do no harm |
| `bad_deck_entries`, `website_buttons_keep_your_changes`, `website_buttons_keep_the_rest`, `late_video_picture` | Hand-edited decks, the website editor, the Now Playing picture |
| `titles_in_other_alphabets` | Japanese, Korean, Chinese and emoji titles; on Linux, symbols when the fonts are in other folders |
| `screen_left_on_is_switched_off`, `restart_as_normal_user` | After a power cut the extra screen goes off at the next start; started as admin, the app comes back with its own Python |
| `uninstaller` | It cleans this user's folders before asking for admin, and says what's left. The real commands are replaced by notes |
| `linux_volume`, `linux_screen_share_ends` | Volume stops at 100%, Mute treats all tabs alike; a screen share that ends drops the connection instead of freezing (KDE is faked) |
| `unused_screen_gets_extended` | The app chooses Extend when the 3DS screen is missing, and only then |
| `driver_installer` | The driver installer up to where admin is needed, for Windows 10 and 11: the right driver, download, fingerprint, settings and their backup. Creating the monitor itself is **not** covered |
| `deck_editor_buttons`, `deck_editor_window`, `editor_runs_on_its_own` | The deck editor: every button type, clicking, moving, saving, and a crash that stays in the editor |
| `pin_stays_for_the_other_3ds` | Two 3DS pairing at once |
| `linux_screen_share_refused` | Cancel in KDE's popup doesn't break the next connection (KDE itself is faked) |

**Status on 22 Dec 2026: 44 of 44 pass on Windows** (1 is Linux only). On Ubuntu 24.04 (in WSL 1) they pass too, 8 of them skipped as Windows only, and
`run_tray.sh` works there. `run_e2e.sh` can't run in WSL 1: PipeWire needs memfd, which it lacks. uv can also fail there
("Permission denied" on a rename), a WSL 1 limit too. So that day's screen capture on Linux is still untested. If a test fails on only one system, suspect the test before the app.

`-v` shows the PC app's log. Add a test for every bug you fix.

## The fake 3DS by hand
Start the tray app or `python host/host.py --test-pattern`, then:
```
python host/fake_client.py --host 127.0.0.1 --save test.png
```
First time, it asks for the PIN the PC shows. Useful options: `--old3ds`, `--deck-test`, `--stick-test`,
`--kbps-limit 600` (slow Wi-Fi), `--drop-acks 0.1`, `--silent-after 3`, `--port N`.
**Careful:** against the real tray app, `--deck-test` really presses Play/Pause and touches really move the mouse.

To test the 3DS's own MPEG-1 decoder on a PC with gcc:
```
gcc -O2 -shared -fPIC client/source/old3ds.c -o libold3ds.so
python host/fake_client.py --host 127.0.0.1 --old3ds ./libold3ds.so
```

## Linux without KDE
`bash tests/linux/run_e2e.sh` streams a fake screen through a fake portal to the fake 3DS.
`bash tests/linux/run_tray.sh` prints the tray menu and clicks items. Requirements are at the top of each.
On 21 Dec: 27.7 fps with no errors; a touch in the middle lands at 960, 540; all tray clicks work.
They prove our side, not KDE's behaviour.

## Reading the log
Tray > Open log. Every 5 seconds while streaming:
```
29.8 fps sent, 1474 kbps | ms: grab 0.2 scale 0.2 encode 0.8 send 0.5 | 3DS shown+ack: avg 17 ms, max 97 ms | skipped 15 (3DS behind)
```
- **1.0 fps:** the screen isn't changing. Normal.
- **3DS shown+ack:** time from sending a picture until the 3DS reports it shown. Good: average under 40 ms, max
  under 150. **Max stuck at 900-1,000 = the freezes.**
- **No "3DS shown+ack" at all while streaming = wrong PC version is running,** or the 3DS isn't logged in.
- **skipped N:** pictures never sent because the 3DS was behind (before 21 Dec 17:30 it counted checks, so ignore older numbers).
- **quality: X kbps, up to Y fps:** the app lowered or raised the quality to match the Wi-Fi.
- `running from ...`: which copy is running.
- `dxcam: capture lost` then `capture back`: it recovered.

## What's proven on real devices, and what isn't
| Feature | Status |
|---|---|
| New 3DS streaming, touch, deck, pairing, media, Alt+Tab, PiP placement | Works on the owner's console |
| Original 3DS XL + Bazzite: streaming at 20 fps, touch, Brave media | Worked on the tester's devices, 20 Dec |
| Firefox opens instead of Edge | Log showed firefox.exe, 20 Dec |
| Circle pad mouse, hold-A drag, C-stick scroll, glass deck | Work on the owner's New 3DS, 21 Dec |
| **"OLD version" message on the 3DS** | **Builds; not seen running** |
| Autostart repair on real Windows | Works: switched to the installed copy on the owner's PC, 22 Dec |
| Capture recovery after Win+L; display on and off with the connection | Confirmed, 21 Dec |
| Windows installer on a clean PC, including the display driver | Works, 22 Dec, on a second PC (laptop with NVIDIA and AMD graphics), after the driver step was rewritten (see DECISIONS.md). 25-30 fps. The screen first had to be set to Extend by hand; the app does that itself now (tried on the owner's main PC with "PC screen only", not yet with "Duplicate"). Screen on/off also works on battery. After a restart the screen stayed off; fixed, and confirmed there after a real restart. **Not fully checked: uninstall.bat** |
| Windows 10 | Works on a friend's PC with an original 3DS XL, 22 Dec, once the installer used the older driver there (DECISIONS.md). Reported fixed there, 23 Dec: green strips, missing mouse pointer, YouTube on the wrong screen, Desktop pressed twice |
| **Linux: tray in real Plasma, black-screen retry, window moving, relative mouse** | **Not confirmed** |
| Linux: a key repeating after the Desktop button, tiny Steam notifications (KDE setting) | Reported fixed on the tester's PC, 23 Dec |
| Version 1.0.0, an hour of video on the owner's New 3DS | 39 min near-perfect in one spot (longest delay 0.28 s, 25 fps), 22 min in a weaker spot (6% of 5 s stretches over 0.5 s, longest 1.0 s), 23 Dec |
| 60 fps, wide mode | Little or no testing |

Move rows up as they're confirmed.
