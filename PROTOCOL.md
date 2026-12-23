# Pocket Monitor network protocol, version 1

Used by `host/host.py` + `host/pairing.py` (PC), `client/source/main.c` (3DS) and
`host/fake_client.py` (test 3DS). Checked against that code on 21 Dec 2026.

## Finding the PC
The PC broadcasts `"3DSMON1"` + `u16 LE tcp_port` to **UDP 47171** once a second. The 3DS
listens for it, unless `sdmc:/3ds/3dsmonitor/host.txt` contains `IP` or `IP:port`.

## Connection
**TCP, default port 47172.** Every packet, both directions:

    u32 LE  length    counts the type byte + payload
    u8      type
    ...     payload

- All numbers are little-endian.
- The PC rejects packets over 4,096 bytes; the 3DS accepts up to about 1 MB.
- Both sides ignore types they don't know, so new types are safe to add.
- The 3DS uses a non-blocking socket. If its small send buffer is full, it **drops** that packet.
- One 3DS at a time. A new logged-in connection replaces the current one.

## Login (always first)
1. 3DS -> **AUTH_REQ 0x14**, 18 bytes: `u8 version (1)`, `u8[16] device id`, `u8 model`
   (1 = original 3DS / 2DS, 0 = New 3DS family). The device id is random, made once, stored in
   `sdmc:/3ds/3dsmonitor/device.bin`. The PC also accepts 17 bytes (no model = New 3DS).
2. PC -> **CHALLENGE 0x06**, 33 bytes: `u8[16] PC id`, `u8[16] nonce`, `u8 mode`
   - mode 0, known 3DS: it answers **AUTH_RESP 0x15** = HMAC-SHA256(key, nonce + PC id), 32 bytes,
     or **REPAIR 0x18** (empty) if it has lost its key, after which the PC asks it to pair.
   - mode 1, pair: the PC shows a 4-digit PIN; the 3DS sends **PIN 0x16** = `u32`.
   - mode 2, pairing is switched off on this PC: logged in, no AUTH_RESULT follows.
3. PC -> **AUTH_RESULT 0x07**: `u8` 0 = refused (then closed), 1 = accepted (+ `u8[16] key` when
   just paired), 2 = wrong PIN, try again. After 3 wrong
   PINs, from all connections together, the PC answers 0 to every pairing for 30 s; that doubles each time, up to 1 hour.

Until login succeeds, the PC ignores everything else and the 3DS **sends nothing else**.
Keys per PC (up to 8) are in `sdmc:/3ds/3dsmonitor/keys.bin`.
This is access control, **not encryption**: video and input travel in the clear.

**Version mismatch.** A 3DS app from before pairing opens with IDR_REQ: the PC refuses it and
logs why. A PC app from before pairing sends HELLO without a login: the 3DS (since 21 Dec)
shows "The PC is running an OLD version" and stops. So a current PC must never send HELLO
before login.

## PC -> 3DS
| Type | Name | Payload |
|---|---|---|
| 0x01 | HELLO | `u16 width` (400 or 800), `u16 height` (240), `u8 wide`, `u8 version` (1) |
| 0x02 | NAL (video) | New 3DS: one H.264 NAL unit starting `00 00 01`. Original 3DS: `u8 show` + one MPEG-1 picture (below) |
| 0x03 | BOTTOM_IMAGE | `u8 format` (1) + zlib(RGB565 LE, 153,600 bytes, framebuffer layout = 320x240 image rotated 90 degrees clockwise) |
| 0x04 | BOTTOM_CONSOLE | empty: bottom screen back to status text (touchpad mode) |
| 0x05 | CONFIG | `u16` bottom-backlight idle timeout in seconds, 0 = never |
| 0x08 | SOUND | `u8 id` (1 = click) |
| 0x09 | FPS | `u8` pictures per second to expect; sent after CONFIG and when adaptive quality changes it. At 30 or less a New 3DS shows each picture for two screen refreshes, to space them evenly |
| 0x0A | FILL | empty; ignore it. Sent a few times while a picture is late, so a lost packet is noticed and resent sooner |

**Video, New 3DS:** H.264 Baseline, no B-frames, one slice per frame, SPS/PPS before every
keyframe, no SEI/AUD. Pictures are rotated 90 degrees clockwise (240 wide x 400 or 800 tall)
so the hardware decoder writes them straight into the framebuffer.

**Video, original 3DS:** MPEG-1, 240x400, at most 20 fps, no wide mode. Every picture is sent
twice: `show = 1` is drawn and acknowledged; `show = 0` is a tiny "nothing changed" copy that
must be decoded but not drawn or acknowledged. Why: DECISIONS.md, "Original 3DS video".

## 3DS -> PC
| Type | Name | Payload |
|---|---|---|
| 0x10 | TOUCH | `u8 state` (1 down/move, 0 up), `u16 x` (0-319), `u16 y` (0-239) |
| 0x11 | BUTTONS | `u32` libctru key bits newly pressed (D-pad auto-repeats). START is never sent |
| 0x12 | IDR_REQ | empty: please send a keyframe (at most twice a second) |
| 0x13 | ACK | `u32` pictures handled since connecting. Cumulative, so a lost one is covered by the next |
| 0x17 | STATUS | `u8 battery %`, `u8 charging`, `u8 Wi-Fi 0-3`, every 5 s |
| 0x19 | STICK | 4 x `s16`: circle pad x, y, C-stick x, y (about -156..156, up is positive). About 60 a second while pushed, then one all-zero packet |
| 0x1A | HELD | `u32` which of A and L are held, sent on change and once after login. Receiving it at all tells the PC to treat A as press-and-hold; without it A is a plain click |

## Staying alive
The PC sends at least one picture a second; the 3DS acknowledges each. If the PC hears nothing
for 5 s it drops the connection. The 3DS reconnects by itself.

## Adding a message
Pick an unused type (next free: 0x0B PC -> 3DS, 0x1B 3DS -> PC). Add it to `host.py`, `main.c`,
`fake_client.py` and this file, then add a test to `tests/run_tests.py`.
