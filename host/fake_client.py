"""Pretend to be the 3DS: pair/authenticate, decode the stream, report stats.

Check the PC side without the console:
    python fake_client.py --host 127.0.0.1 --save frame.png
The first run pairs: type the PIN the tray shows (or pass --pin 1234).
Finds the host by its UDP beacon unless --host is given.
"""
import argparse
import hashlib
import hmac
import json
import os
import random
import re
import secrets
import socket
import struct
import time
import zlib

import av
import numpy as np
import cv2

BEACON_PORT = 47171
T_HELLO, T_NAL, T_BIMG, T_BCON, T_CONFIG, T_CHAL, T_RESULT, T_SOUND, T_FPS = 1, 2, 3, 4, 5, 6, 7, 8, 9
T_TOUCH, T_BUTTONS, T_IDR, T_ACK, T_AUTH, T_RESP, T_PIN, T_STATUS, T_REPAIR = (
    0x10, 0x11, 0x12, 0x13, 0x14, 0x15, 0x16, 0x17, 0x18)


def discover(timeout):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("", BEACON_PORT))
    s.settimeout(timeout)
    data, addr = s.recvfrom(64)
    if not data.startswith(b"3DSMON1"):
        raise SystemExit("unexpected beacon")
    return addr[0], struct.unpack("<H", data[7:9])[0]


def recv_exact(sock, n):
    b = b""
    while len(b) < n:
        c = sock.recv(n - len(b))
        if not c:
            raise ConnectionError("host closed")
        b += c
    return b


def recv_pkt(sock):
    ln, t = struct.unpack("<IB", recv_exact(sock, 5))
    return t, recv_exact(sock, ln - 1)


def send_pkt(sock, t, payload=b""):
    sock.sendall(struct.pack("<IB", len(payload) + 1, t) + payload)


class Identity:
    """Like the 3DS's sdmc:/3ds/3dsmonitor/ files: a device id and per-PC keys."""
    def __init__(self, path):
        self.path = path
        try:
            self.d = json.load(open(path))
        except (OSError, ValueError):
            self.d = {"device_id": secrets.token_hex(16), "keys": {}}
            self.save()

    def save(self):
        json.dump(self.d, open(self.path, "w"))


def get_pin(a):
    if a.pin:
        return a.pin
    if a.pin_from_log:  # tests: read the PIN the host printed
        for _ in range(50):
            m = re.findall(r"PIN (\d{4})", open(a.pin_from_log).read())
            if m:
                return m[-1]
            time.sleep(0.1)
    return input("PIN shown on the PC: ").strip()


def authenticate(sock, a, ident):
    send_pkt(sock, T_AUTH, b"\x01" + bytes.fromhex(ident.d["device_id"]) + (b"\x01" if a.old3ds is not None else b""))
    host_id = b""
    while True:
        t, p = recv_pkt(sock)
        if t == T_CHAL:
            host_id, nonce, mode = p[:16], p[16:32], p[32]
            if mode == 2:
                print("AUTH: PC doesn't require pairing")
                return True
            if mode == 0:
                key = ident.d["keys"].get(host_id.hex())
                if key and not a.lost_key:
                    send_pkt(sock, T_RESP, hmac.new(bytes.fromhex(key), nonce + host_id, hashlib.sha256).digest())
                else:
                    print("AUTH: no key for this PC; asking to pair again")
                    send_pkt(sock, T_REPAIR)
            else:
                pin = get_pin(a)
                print("AUTH: entering PIN", pin)
                send_pkt(sock, T_PIN, struct.pack("<I", int(pin)))
        elif t == T_RESULT:
            if p[0] == 1:
                if len(p) >= 17:
                    ident.d["keys"][host_id.hex()] = p[1:17].hex()
                    ident.save()
                    print("AUTH: paired, key saved")
                else:
                    print("AUTH: key accepted")
                return True
            if p[0] == 2:
                print("AUTH: wrong PIN, try again")
                a.pin = None
                send_pkt(sock, T_PIN, struct.pack("<I", int(get_pin(a))))
                continue
            print("AUTH: refused")
            return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host")
    ap.add_argument("--port", type=int, default=47172)
    ap.add_argument("--seconds", type=float, default=8)
    ap.add_argument("--save", help="write the last decoded frame (un-rotated) to this PNG")
    ap.add_argument("--request-idr-at", type=float, default=3.0)
    ap.add_argument("--identity", default=os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                       "fake_client_identity.json"))
    ap.add_argument("--pin")
    ap.add_argument("--pin-from-log", help=argparse.SUPPRESS)
    ap.add_argument("--lost-key", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--silent-after", type=float, default=0, help="stop talking after N s (tests the watchdog)")
    ap.add_argument("--old3ds", metavar="LIB", nargs="?", const="",
                    help="act as an original 3DS (MPEG-1). LIB: the 3DS decoder built as a "
                         ".so (gcc -shared -fPIC client/source/old3ds.c); else PyAV decodes")
    ap.add_argument("--drop-acks", type=float, default=0,
                    help="drop this fraction of acks (the real 3DS drops one when its send buffer is full)")
    ap.add_argument("--kbps-limit", type=float, default=0,
                    help="read no faster than this (simulates slow Wi-Fi / a busy 3DS)")
    ap.add_argument("--stalls", action="store_true",
                    help="stop reading for 0.36 s about once a second (what a lost Wi-Fi packet looks like)")
    ap.add_argument("--stick-test", action="store_true",
                    help="hold A + circle pad right, release, C-stick up, then a small push (circle pad mouse)")
    ap.add_argument("--deck-test", action="store_true",
                    help="press R, tap Play/Pause on the deck, press R again; report bottom-screen packets")
    a = ap.parse_args()

    host, port = (a.host, a.port) if a.host else discover(5)
    print("host", host, port)
    sock = socket.create_connection((host, port), timeout=10)
    if not authenticate(sock, a, Identity(a.identity)):
        return
    sock.settimeout(10)
    send_pkt(sock, T_IDR)
    send_pkt(sock, T_STATUS, bytes([81, 1, 3]))  # battery 81 %, charging, Wi-Fi 3/3

    dec = av.CodecContext.create("mpeg1video" if a.old3ds is not None else "h264", "r")
    if a.old3ds is not None:  # one picture in, one picture out (no frame threads, no reordering)
        dec.thread_count = 1
        dec.options = {"flags": "low_delay"}
    m1 = fb = None
    if a.old3ds:
        import ctypes
        m1 = ctypes.CDLL(a.old3ds)
        m1.m1_decode.argtypes = (ctypes.c_char_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_int,
                                 ctypes.c_int, ctypes.c_int)
        m1.m1_start()
        fb = (ctypes.c_uint16 * (240 * 400))()
    nal_types, frames, nbytes, errors, err_types, slices = {}, 0, 0, 0, {}, 0
    last, bottom, sounds = None, [], 0
    t0 = time.time()
    idr_sent, idr_count, deck_step = False, 0, 0
    next_stall = t0 + 1
    while time.time() - t0 < a.seconds:
        if a.silent_after and time.time() - t0 > a.silent_after:
            print(f"going silent after {a.silent_after} s")
            time.sleep(max(0, a.seconds - (time.time() - t0)))
            break
        t, p = recv_pkt(sock)
        if a.stalls and time.time() > next_stall:
            time.sleep(0.36)
            next_stall = time.time() + 0.7
        if a.kbps_limit:
            time.sleep(len(p) * 8 / (a.kbps_limit * 1000))
        if t == T_HELLO:
            print("HELLO width=%d height=%d wide=%d version=%d" % struct.unpack("<HHBB", p[:6]))
            continue
        if t == T_BIMG:
            bottom.append(("image", len(zlib.decompress(p[1:]))))
            continue
        if t == T_BCON:
            bottom.append(("console", 0))
            continue
        if t == T_CONFIG:
            print("CONFIG backlight_timeout =", struct.unpack("<H", p[:2])[0], "s")
            continue
        if t == T_FPS:
            print("FPS to expect =", p[0])
            continue
        if t == T_SOUND:
            sounds += 1
            continue
        if t != T_NAL:
            continue
        if a.old3ds is not None:  # [show flag][MPEG-1 picture]
            nal_types["mpeg1"] = nal_types.get("mpeg1", 0) + 1
            nbytes += len(p)
            show = p[0] == 1
            if m1 is not None:
                r = m1.m1_decode(p[1:], len(p) - 1, fb, 240, 400, int(show))
                if show:
                    if r == 1:
                        frames += 1
                        rgb = np.frombuffer(fb, np.uint16).reshape(400, 240)
                        last = np.dstack([(rgb & 31) * 255 // 31, ((rgb >> 5) & 63) * 255 // 63,
                                          (rgb >> 11) * 255 // 31]).astype(np.uint8)
                    else:
                        errors += 1
            else:
                for f in dec.decode(av.Packet(p[1:])):
                    if show:
                        frames += 1
                        last = f.to_ndarray(format="bgr24")
            if show:
                slices += 1
                send_pkt(sock, T_ACK, struct.pack("<I", slices))
        if a.old3ds is None:  # New 3DS: H.264 NAL units
            assert p[:3] == b"\x00\x00\x01", "NAL must start with 00 00 01"
            nt = p[3] & 0x1F
            nal_types[nt] = nal_types.get(nt, 0) + 1
            if nt == 5:
                idr_count += 1
            if nt == 7 and "profile" not in nal_types:
                nal_types["profile"] = p[4]  # profile_idc: 66 = Baseline
            nbytes += len(p)
            if nt in (1, 5):  # ack each slice like the 3DS does (host measures latency)
                slices += 1
                if not (a.drop_acks and random.random() < a.drop_acks):
                    send_pkt(sock, T_ACK, struct.pack("<I", slices))
            try:
                for f in dec.decode(av.Packet(p)):
                    frames += 1
                    last = f.to_ndarray(format="bgr24")
            except av.error.FFmpegError:
                if nt not in (7, 8):  # PyAV rejects SPS/PPS sent alone; harmless
                    errors += 1
                    err_types[nt] = err_types.get(nt, 0) + 1
        el = time.time() - t0
        if a.stick_test:
            T_STICK, T_HELD = 0x19, 0x1A
            def stick(x, y, cx, cy):
                send_pkt(sock, T_STICK, struct.pack("<hhhh", x, y, cx, cy))
            if deck_step == 0 and el > 1.0:
                send_pkt(sock, T_HELD, struct.pack("<I", 1)); deck_step = 1                    # A down
            elif deck_step == 1 and el < 1.5:
                stick(150, 0, 0, 0)                                                            # full right
            elif deck_step == 1:
                stick(0, 0, 0, 0); send_pkt(sock, T_HELD, struct.pack("<I", 0)); deck_step = 2  # release
            elif deck_step == 2 and 2.0 < el < 2.5:
                stick(0, 0, 0, 150)                                                            # C-stick up
            elif deck_step == 2 and el >= 2.5:
                stick(0, 0, 0, 0); deck_step = 3
            elif deck_step == 3 and 3.0 < el < 3.5:
                stick(0, 40, 0, 0)                                                             # small push up
            elif deck_step == 3 and el >= 3.5:
                stick(0, 0, 0, 0); deck_step = 4
        elif a.deck_test:
            if deck_step == 0 and el > 1:
                send_pkt(sock, T_BUTTONS, struct.pack("<I", 1 << 8)); deck_step = 1           # R
            elif deck_step == 1 and el > 1.5:
                send_pkt(sock, T_TOUCH, struct.pack("<BHH", 1, 120, 120)); deck_step = 2      # tap Play/Pause
            elif deck_step == 2 and el > 1.7:
                send_pkt(sock, T_TOUCH, struct.pack("<BHH", 0, 120, 120)); deck_step = 3
            elif deck_step == 3 and el > 2.5:
                send_pkt(sock, T_BUTTONS, struct.pack("<I", 1 << 8)); deck_step = 4           # R again
        elif frames % 10 == 1:
            send_pkt(sock, T_TOUCH, struct.pack("<BHH", 1, 160, 120))
        if not idr_sent and el > a.request_idr_at:
            send_pkt(sock, T_IDR)
            idr_sent = True
    if not a.silent_after:
        send_pkt(sock, T_TOUCH, struct.pack("<BHH", 0, 160, 120))
    dt = time.time() - t0
    print(f"decoded {frames} frames in {dt:.1f}s = {frames / dt:.1f} fps, "
          f"{nbytes * 8 / dt / 1000:.0f} kbps, decode errors {errors}")
    print("NAL types seen:", nal_types, "IDR slices:", idr_count, "errors by NAL type:", err_types)
    if a.deck_test:
        print("bottom-screen packets:", bottom, "| click sounds:", sounds)
    if last is not None:
        print("decoded frame shape (rotated, h x w x c):", last.shape)
        if a.save:
            cv2.imwrite(a.save, cv2.rotate(last, cv2.ROTATE_90_COUNTERCLOCKWISE))
            print("saved", a.save)


if __name__ == "__main__":
    main()
