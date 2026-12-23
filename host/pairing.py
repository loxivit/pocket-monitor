"""Pairing: only 3DS consoles you approved can connect and control this PC.

First connection from a new 3DS: the PC shows a 4-digit PIN (tray notification);
the 3DS user types it on the system number pad. On success the PC gives that
3DS a random 16-byte key. Every later connection: the PC sends a random nonce
and the 3DS answers HMAC-SHA256(key, nonce + host_id), so the key never crosses
the network again.

Limits: this is access control, not encryption. Video and input travel in the
clear; someone capturing Wi-Fi traffic during pairing could copy the key.
"""
import hashlib
import hmac
import json
import os
import secrets
import struct
import threading
import time

T_CHALLENGE, T_AUTH_RESULT = 0x06, 0x07
T_AUTH_REQ, T_AUTH_RESP, T_PIN, T_REPAIR = 0x14, 0x15, 0x16, 0x18
PIN_TRIES = 3
PIN_PAUSE, PIN_PAUSE_MAX = 30, 3600  # seconds without pairing after that many wrong PINs; doubles each time


class PairingStore:
    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()
        self.wrong, self.pause, self.blocked_until = 0, PIN_PAUSE, 0.0
        self.pin_shown = None
        self.data = {"host_id": secrets.token_hex(16), "paired": {}}
        try:
            with open(path, encoding="utf-8") as f:
                self.data.update(json.load(f))
        except (OSError, ValueError):
            self._save()

    def _save(self):
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.data, f, indent=2)
        os.replace(tmp, self.path)

    @property
    def host_id(self):
        return bytes.fromhex(self.data["host_id"])

    def key_for(self, device_id):
        with self.lock:
            e = self.data["paired"].get(device_id.hex())
            return bytes.fromhex(e["key"]) if e else None

    def add(self, device_id, addr):
        key = secrets.token_bytes(16)
        with self.lock:
            self.data["paired"][device_id.hex()] = {
                "key": key.hex(), "ip": addr, "paired": time.strftime("%Y-%m-%d %H:%M")}
            self._save()
        return key

    def blocked(self):
        """Seconds until pairing is possible again (0 = now)."""
        return max(0.0, self.blocked_until - time.monotonic())

    def check_pin(self, right):
        """May this 3DS pair? Wrong PINs count for all connections together: otherwise
        reconnecting gives endless tries, and 10,000 PINs are guessed in seconds."""
        with self.lock:
            if self.blocked():
                return False
            if right:
                self.wrong, self.pause = 0, PIN_PAUSE
                return True
            self.wrong += 1
            if self.wrong >= PIN_TRIES:
                self.wrong, self.blocked_until = 0, time.monotonic() + self.pause
                self.pause = min(self.pause * 2, PIN_PAUSE_MAX)
            return False

    def count(self):
        return len(self.data["paired"])

    def forget_all(self):
        with self.lock:
            self.data["paired"] = {}
            self._save()


def expected_mac(key, nonce, host_id):
    return hmac.new(key, nonce + host_id, hashlib.sha256).digest()


def handshake(sock, addr, store, recv_packet, send_packet, on_pin, log):
    """Runs before streaming. Returns True if this 3DS may connect.
    recv_packet() -> (type, payload); send_packet(type, payload)."""
    raw_recv = recv_packet

    first = [True]

    def recv_packet():  # ignore anything that isn't part of the handshake
        while True:
            t, p = raw_recv()
            if first[0] and t != T_AUTH_REQ:
                # 3DS apps from before pairing open with a keyframe request
                raise ConnectionError("this 3DS is running an older Pocket Monitor app; copy the new "
                                      "client\\3ds-monitor.3dsx to the SD card (sdmc:/3ds/)")
            first[0] = False
            if t in (T_AUTH_REQ, T_AUTH_RESP, T_PIN, T_REPAIR):
                return t, p

    sock.settimeout(15)
    t, p = recv_packet()
    if t != T_AUTH_REQ or len(p) < 17:
        log(f"pairing: {addr} sent no hello (old 3DS app?); refusing")
        send_packet(T_AUTH_RESULT, b"\x00")
        return False
    device_id = p[1:17]
    nonce = secrets.token_bytes(16)
    key = store.key_for(device_id)
    if key is not None:
        send_packet(T_CHALLENGE, store.host_id + nonce + b"\x00")
        t, p = recv_packet()
        if t == T_AUTH_RESP and hmac.compare_digest(p[:32], expected_mac(key, nonce, store.host_id)):
            send_packet(T_AUTH_RESULT, b"\x01")
            return True
        if t != T_REPAIR:  # wrong answer: refuse (a 3DS that lost its key sends REPAIR instead)
            log(f"pairing: {addr} failed the key check")
            send_packet(T_AUTH_RESULT, b"\x00")
            return False
        log(f"pairing: {addr} lost its key; pairing again")
    # pair with a PIN
    if store.blocked():
        log(f"pairing: too many wrong PINs; {addr} can try again in {store.blocked():.0f} s")
        send_packet(T_AUTH_RESULT, b"\x00")
        return False
    pin = f"{secrets.randbelow(10000):04d}"
    log(f"pairing: new 3DS at {addr}. PIN {pin}")
    store.pin_shown = pin
    on_pin(pin)
    try:
        sock.settimeout(180)  # time to read the PIN and type it
        send_packet(T_CHALLENGE, store.host_id + nonce + b"\x01")
        while True:
            t, p = recv_packet()
            if t != T_PIN or len(p) < 4:
                return False
            if store.check_pin(hmac.compare_digest(f"{struct.unpack('<I', p[:4])[0]:04d}", pin)):
                key = store.add(device_id, addr)
                send_packet(T_AUTH_RESULT, b"\x01" + key)
                log(f"pairing: {addr} paired")
                return True
            wait = store.blocked()
            log(f"pairing: wrong PIN from {addr}" + (f"; no pairing for {wait:.0f} s" if wait else ""))
            send_packet(T_AUTH_RESULT, b"\x00" if wait else b"\x02")  # 2 = wrong, try again
            if wait:
                return False
    finally:
        if store.pin_shown == pin:  # not if another 3DS is waiting for a newer one
            on_pin(None)
