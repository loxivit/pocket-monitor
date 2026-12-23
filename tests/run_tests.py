"""One command that checks the PC side end to end, using a fake 3DS.

    python tests/run_tests.py            all tests
    python tests/run_tests.py stick deck only the tests whose name contains a word
    python tests/run_tests.py -v         show the host's log too

Safe on a real PC while the tray app is running: it uses its own port, sends no
beacon (a real 3DS won't find it), uses a test pattern instead of the screen, and
replaces every mouse / keyboard / media action with a recorder. Settings go to a
temporary folder. Needs only host/requirements.txt.
"""
import contextlib
import hashlib
import hmac
import importlib.machinery
import importlib.util
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOST = os.path.join(ROOT, "host")
sys.path.insert(0, HOST)
TMP = tempfile.mkdtemp(prefix="pocketmon-test-")
os.environ["APPDATA"] = TMP  # the tray module makes its settings folder on import
VERBOSE = "-v" in sys.argv

import host  # noqa: E402

PORT = 47872
LINES = []
REC = []       # every input / media action the host tried to perform
if not VERBOSE:
    host.print = lambda *a, **k: None  # the host's log() prints; keep the output readable
host.log_hooks.append(LINES.append)


def recv_exact(s, n):
    """Read exactly n bytes. (socket.MSG_WAITALL fails on Windows when the
    socket has a timeout: WinError 10045.)"""
    data = b""
    while len(data) < n:
        chunk = s.recv(n - len(data))
        if not chunk:
            raise ConnectionError(f"closed after {len(data)} of {n} bytes")
        data += chunk
    return data

# --- replace everything that would touch the real PC
host.mouse_move = lambda x, y, extra_flags=0: REC.append(("move", x, y))
host.mouse_rel = lambda dx, dy: REC.append(("rel", dx, dy))
host.mouse_button = lambda d, u: REC.append(("button", bool(d), bool(u)))
host.wheel = lambda c: REC.append(("wheel", c * 120))
host.wheel_units = lambda u: REC.append(("wheel", u))
host.tap_key = lambda vk, extended=False: REC.append(("key", vk))
host.send_chord = lambda vks: (REC.append(("chord", tuple(vks))), (1, 1))[1]
host.launch = lambda target: REC.append(("launch", target))
REAL_PULL = host.pull_foreground_window
host.pull_foreground_window = lambda mon: REC.append(("pull",))
for name, val in (("MOUSEEVENTF_LEFTDOWN", 2), ("MOUSEEVENTF_LEFTUP", 4),
                  ("MOUSEEVENTF_RIGHTDOWN", 8), ("MOUSEEVENTF_RIGHTUP", 16)):
    if not host.IS_WIN:  # placeholders (0) off Windows
        setattr(host, name, val)


class FakeMedia:
    state = {"now": None, "volume": (0.5, False)}
    def do(self, action): REC.append(("media", action))
    def timeline(self): return None
    def stop(self): pass


class FakeIcons:
    def get(self, domain): return None


class Running:
    """A host server on the test port, in its own settings folder."""
    def __init__(self, **cfg):
        self.dir = tempfile.mkdtemp(dir=TMP)
        self.log = os.path.join(self.dir, "log.txt")
        self.srv = host.Server({"port": PORT, "beacon": False, "test_pattern": True, "vdd": "off",
                                "cursor": False, "require_pairing": False,
                                "deck_path": os.path.join(self.dir, "deck.json"), **cfg})
        self.srv.media, self.srv.icons = FakeMedia(), FakeIcons()

    def __enter__(self):
        LINES.clear(), REC.clear()
        self.f = open(self.log, "w", buffering=1)
        self.hook = lambda s: self.f.write(s + "\n")
        host.log_hooks.append(self.hook)
        self.srv.start()
        return self

    def __exit__(self, *a):
        self.srv.stop()
        host.log_hooks.remove(self.hook)
        self.f.close()

    def client(self, *args, seconds=4):
        r = subprocess.run([sys.executable, os.path.join(HOST, "fake_client.py"), "--host", "127.0.0.1",
                            "--port", str(PORT), "--seconds", str(seconds), "--request-idr-at", "1.5",
                            "--identity", os.path.join(self.dir, "id.json"), *args],
                           capture_output=True, text=True, timeout=60)
        time.sleep(0.3)
        return r.stdout + r.stderr


def cv2_noise(rng):
    """A detailed picture that needs the full bitrate."""
    return host.cv2.resize(rng.integers(0, 255, (50, 30, 3), host.np.uint8), (240, 400))


def fps_and_errors(out):
    m = re.search(r"= ([\d.]+) fps,.*decode errors (\d+)", out)
    assert m, "the fake 3DS decoded nothing:\n" + out[-800:]
    return float(m.group(1)), int(m.group(2))


# ---------------------------------------------------------------- tests

def test_stream_new_3ds():
    """New 3DS: H.264 Baseline at about 30 fps, no decode errors."""
    with Running() as r:
        out = r.client()
        fps, err = fps_and_errors(out)
        assert fps > 24 and err == 0, (fps, err)
        assert "FPS to expect = 30" in out, out
        return f"{fps} fps"


def test_stream_original_3ds():
    """Original 3DS: MPEG-1, at most 20 fps, hidden second copy of each picture."""
    with Running() as r:
        out = r.client("--old3ds")
        fps, err = fps_and_errors(out)
        assert 14 < fps < 21 and err == 0, (fps, err)
        assert any("original 3DS" in line for line in LINES)
        return f"{fps} fps"


def test_original_3ds_draws_whole_pictures():
    """The original 3DS's own decoder shows what was sent, also when most of the picture stays the same."""
    import ctypes, shutil
    enc = host.Mpeg1Encoder(240, 400, 20, 1500)
    pics, packets = [], []
    for i in range(40):  # a window sliding over a dark desktop
        p = host.np.full((400, 240, 3), 20, host.np.uint8)
        p[300 - 6 * i:340 - 6 * i, 20:230] = (60, 180, 60)
        pics.append(p)
        packets.append(enc.encode(p, i == 0))
    assert all(d.endswith(b"\0\0\0") for pair in packets for _, d in pair)
    if not shutil.which("gcc"):
        return "padding only, no gcc for the real decoder"
    with tempfile.TemporaryDirectory() as d:
        lib = os.path.join(d, "old3ds.so")
        subprocess.run(["gcc", "-O2", "-w", "-shared", "-fPIC", os.path.join(ROOT, "client", "source", "old3ds.c"),
                        "-o", lib], check=True)
        dec = ctypes.CDLL(lib)
        dec.m1_decode.argtypes = (ctypes.c_char_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int)
        assert dec.m1_start()
        for i, pair in enumerate(packets):
            fb = host.np.zeros((400, 240), host.np.uint16)
            for show, data in pair:
                dec.m1_decode(data, len(data), fb.ctypes.data, 240, 400, int(show))
            green = ((fb >> 5) & 63).astype(int) * 4
            wrong = int((abs(green - pics[i][:, :, 1].astype(int)) > 60).sum())
            assert wrong < 400, (i, wrong)
        dec.m1_stop()


def test_moved_screen_is_followed():
    """Windows moves the 3DS screen while streaming: pointer, touch and browser windows follow."""
    if not host.IS_WIN:
        return "Windows only"
    a, b = socket.socketpair()
    find, cur = host.find_monitor, host.cursor_state
    mon = {"left": 2560, "top": 0, "width": 800, "height": 480}
    s = host.Session(a, ("127.0.0.1", 0), dict(host.DEFAULTS), mon, None)
    pointer = host.CursorOverlay(s.mon)
    try:
        host.cursor_state = lambda: ((-400, 200), 1)
        assert pointer.state() is None
        host.find_monitor = lambda cfg, quiet=False: {**mon, "left": -800, "top": 100}
        threading.Thread(target=s.watchdog, daemon=True).start()
        time.sleep(1.5)
        assert pointer.state(), "pointer not drawn"
        assert (s.input.mon["left"], s.input.mon["top"]) == (-800, 100)
    finally:
        s.kill()
        time.sleep(1.1)  # the watchdog must be gone before the real functions are back
        host.find_monitor, host.cursor_state = find, cur
        a.close(), b.close()


def test_pairing():
    """PIN once, then the saved key is accepted; a lost key asks for a new PIN."""
    with Running(require_pairing=True) as r:
        log = ("--pin-from-log", r.log)
        assert "paired, key saved" in r.client(*log, seconds=1)
        assert "key accepted" in r.client(seconds=1)
        assert "paired, key saved" in r.client(*log, "--lost-key", seconds=1)


def test_wrong_pin():
    """Three wrong PINs: refused."""
    with Running(require_pairing=True) as r:
        s = socket.create_connection(("127.0.0.1", PORT), timeout=5)
        def pkt(t, p=b""): s.sendall(struct.pack("<IB", len(p) + 1, t) + p)
        def recv():
            n, t = struct.unpack("<IB", recv_exact(s, 5))
            return t, recv_exact(s, n - 1)
        pkt(0x14, b"\x01" + b"\x07" * 16 + b"\x00")
        assert recv()[1][32] == 1, "should ask to pair"
        pin = int(re.search(r"PIN (\d{4})", " ".join(LINES)).group(1))
        got = []
        for _ in range(3):
            pkt(0x16, struct.pack("<I", (pin + 1) % 10000))
            got.append(recv()[1][0])
        assert got == [2, 2, 0], got
        s.close()


class Raw:
    """A bare connection to the test server, for things the fake 3DS never does."""
    def __init__(self, device=7, timeout=6):
        self.s = socket.create_connection(("127.0.0.1", PORT), timeout=timeout)
        self.send(0x14, b"\x01" + bytes([device]) * 16 + b"\x00")

    def send(self, t, p=b""):
        self.s.sendall(struct.pack("<IB", len(p) + 1, t) + p)

    def recv(self):
        n, t = struct.unpack("<IB", recv_exact(self.s, 5))
        return t, recv_exact(self.s, n - 1)

    def streams(self):
        """Does a picture arrive (before the PC hangs up or goes silent)?"""
        try:
            while self.recv()[0] != 2:
                pass
            return True
        except OSError:
            return False


def pair(c):
    assert c.recv()[1][32] == 1, "should ask to pair"
    pin = int(re.findall(r"PIN (\d{4})", " ".join(LINES))[-1])
    c.send(0x16, struct.pack("<I", pin))
    t, p = c.recv()
    assert p[0] == 1 and len(p) == 17, p
    return p[1:]


def slow_setup(seconds):
    """The virtual display takes a moment to appear. Returns the undo function."""
    real = host.wait_for_monitor
    host.wait_for_monitor = lambda c, **k: (time.sleep(seconds), real(c, **k))[1]
    return lambda: setattr(host, "wait_for_monitor", real)


def test_pin_guessing_is_blocked():
    """Wrong PINs count over all connections, then pairing pauses, even for the right PIN."""
    with Running(require_pairing=True) as r:
        waiting = Raw(1)
        waiting.recv()
        pin = int(re.search(r"PIN (\d{4})", " ".join(LINES)).group(1))
        for n in range(3):  # a new connection for every guess
            c = Raw(2 + n)
            c.recv()
            other = int(re.findall(r"PIN (\d{4})", " ".join(LINES))[-1])
            c.send(0x16, struct.pack("<I", (other + 1) % 10000))
            assert c.recv()[1][0] == (0 if n == 2 else 2), n
            c.s.close()
        waiting.send(0x16, struct.pack("<I", pin))
        assert waiting.recv()[1] == b"\0", "a PIN was accepted during the pause"
        assert Raw(9).recv() == (7, b"\0"), "a PIN was offered during the pause"
        assert 25 < r.srv.pairing.blocked() <= 30
        r.srv.pairing.blocked_until = 0
        pair(Raw(9))


def test_wrong_key_is_refused():
    with Running(require_pairing=True):
        c = Raw()
        key = pair(c)
        c.s.close()
        for right in (False, True):
            c = Raw()
            p = c.recv()[1]
            assert p[32] == 0
            k = key if right else b"\x55" * 16
            c.send(0x15, hmac.new(k, p[16:32] + p[:16], hashlib.sha256).digest())
            assert c.recv() == (7, bytes([right])), right
            c.s.close()


def test_reconnect_while_connecting():
    """A second connection while the first is still starting takes over."""
    undo = slow_setup(1)
    try:
        with Running() as r:
            first = Raw()
            time.sleep(0.4)
            assert Raw().streams() and not first.streams()
            assert Raw().streams() and r.srv.running
            assert not any("crashed" in line for line in LINES), LINES
    finally:
        undo()


def test_stop_while_connecting():
    """Streaming switched off while a 3DS is connecting: it gets nothing."""
    undo = slow_setup(1)
    try:
        with Running() as r:
            c = Raw()
            time.sleep(0.4)
            r.srv.stop()
            assert not c.streams() and r.srv.status == "stopped", r.srv.status
    finally:
        undo()


def test_forget_disconnects():
    with Running(require_pairing=True) as r:
        c = Raw()
        pair(c)
        assert c.streams()
        r.srv.forget_paired()
        try:
            while True:  # what was already on its way, then the PC hangs up
                c.recv()
        except socket.timeout:
            raise AssertionError("still connected")
        except OSError:
            pass
        assert Raw().recv()[1][32] == 1, "should ask for a PIN again"


def test_colours_keep_file_edits():
    """Colors > Done saves the colours into the file as it is now, and leaves a broken file alone."""
    import json
    with Running() as r:
        path = r.srv.cfg["deck_path"]
        assert Raw().streams()
        deck = r.srv._active.deck
        d = json.load(open(path, encoding="utf-8"))
        d["pages"]["main"][0]["label"] = "MY EDIT"
        json.dump(d, open(path, "w", encoding="utf-8"))
        deck.cfg["theme"]["color1"] = "#123456"

        def done():
            deck.page = "colors"
            deck.touch(1, 250, 215), deck.touch(0, 250, 215)
        done()
        d = json.load(open(path, encoding="utf-8"))
        assert d["pages"]["main"][0]["label"] == "MY EDIT" and d["theme"]["color1"] == "#123456", d
        open(path, "w").write("{oops")
        done()
        assert open(path).read() == "{oops" and any("colours not saved" in line for line in LINES)


def test_log_is_private():
    from logfile import LogFile
    path = os.path.join(TMP, "private.txt")
    f = LogFile(path)
    print("3DS connected from 192.168.1.20 in C:\\Users\\Jo Doe\\x", r"and 'C:\\Users\\Jo Doe\\y'", "/home/jo/z", file=f)
    f.f.close()
    out = open(path, encoding="utf-8").read()
    assert "192" not in out and "Jo" not in out and "jo/" not in out and out.count("[user]") == 3, out
    assert '"' not in host.front_window(), "window titles are private"


def test_display_tasks():
    """The admin tasks run only Windows' own program, away from the user's settings; older ones get
    replaced; a switch that Windows ignores is an error."""
    if not host.IS_WIN:
        return "Windows only"
    import vdd
    made, scripts, on = {}, [], [False]
    real = vdd._run, vdd.device_id, vdd._ps, vdd.is_on, vdd.is_admin, vdd.time

    def run(cmd, timeout=25):
        name = cmd[cmd.index("/tn") + 1]
        return (0, made[name], "") if name in made else (1, "", "")
    clock = [0.0]
    vdd._run, vdd.device_id, vdd.is_on = run, lambda: r"ROOT\DISPLAY\0000", lambda: on[0]
    vdd._ps = lambda script: scripts.append(script) or (0, "", "")
    vdd.is_admin = lambda: False
    vdd.time = types.SimpleNamespace(time=lambda: clock[0], sleep=lambda s: clock.__setitem__(0, clock[0] + s))
    try:
        assert not vdd.tasks_exist()
        made.update({n: r'"C:\py\pythonw.exe" "C:\app\vdd.py" on' for n in vdd.TASK.values()})
        assert not vdd.tasks_exist()
        made.update({n: r'C:\WINDOWS\system32\pnputil.exe /enable-device' for n in vdd.TASK.values()})
        assert vdd.tasks_exist() and not vdd.tasks_exist(current=True)  # usable, but worth replacing
        made.update({n: f"<UserId>S-1-5-18</UserId> {vdd.VERB[k]}" for k, n in vdd.TASK.items()})
        assert vdd.tasks_exist(current=True)
        try:
            vdd.set_enabled(True)
            raise AssertionError("Windows ignored it and nobody noticed")
        except RuntimeError:
            on[0] = True
        vdd.set_enabled(True)
        vdd.create_tasks()
    finally:
        vdd._run, vdd.device_id, vdd._ps, vdd.is_on, vdd.is_admin, vdd.time = real
    assert len(scripts) == 2
    for script, verb in zip(scripts, ("Enable", "Disable")):
        exe = re.search(r"-Execute '([^']+)'", script).group(1)
        assert os.path.isfile(exe) and exe.lower().startswith(os.environ["SystemRoot"].lower()), exe
        for part in ("-NoProfile", f"{verb}-PnpDevice -InstanceId ''ROOT\\DISPLAY\\0000''", "-UserId SYSTEM",
                     "-AllowStartIfOnBatteries", "(A;;GRGX;;;IU)"):
            assert part in script, (part, script)


def test_old_app_refused():
    """A 3DS app from before pairing is refused at once, with a helpful log line."""
    with Running(require_pairing=True):
        s = socket.create_connection(("127.0.0.1", PORT), timeout=5)
        t = time.time()
        s.sendall(struct.pack("<IB", 1, 0x12))
        try:
            closed = s.recv(1) == b""
        except ConnectionError:
            closed = True
        assert closed and time.time() - t < 3
        time.sleep(0.2)
        assert any("older Pocket Monitor app" in line for line in LINES), LINES


def test_login_before_hello():
    """HELLO must only arrive after login: the 3DS app reads an early HELLO as
    "the PC is running an old version" and stops."""
    with Running():
        s = socket.create_connection(("127.0.0.1", PORT), timeout=5)
        s.sendall(struct.pack("<IB", 19, 0x14) + b"\x01" + b"\x22" * 16 + b"\x00")
        n, t = struct.unpack("<IB", recv_exact(s, 5))
        assert t == 0x06, f"first packet was 0x{t:02x}, expected CHALLENGE"
        s.close()


def test_deck():
    """R shows the deck, a tap on Play/Pause runs it once with a click, R goes back."""
    with Running() as r:
        out = r.client("--deck-test")
        assert REC.count(("media", "media:playpause")) == 1, REC
        assert "('image', 153600)" in out and "('console', 0)" in out, out
        assert "click sounds: 1" in out, out


def test_stick():
    """Circle pad: hold A + push right = drag right; C-stick up scrolls up; small push is slow."""
    with Running() as r:
        r.client("--stick-test", seconds=4.5)
        right = sum(a[1] for a in REC if a[0] == "rel")
        up = sum(a[2] for a in REC if a[0] == "rel")
        # the fake 3DS sends one stick packet per frame, so timing makes this approximate
        assert right > 400, right
        assert -120 < up < -5, up
        buttons = [a[1:] for a in REC if a[0] == "button" and a[1:] in ((True, False), (False, True))]
        assert (True, False) in buttons and (False, True) in buttons, REC
        assert sum(a[1] for a in REC if a[0] == "wheel") > 200
        return f"{right} px right, {up} px up"


def test_mouse_button_released_on_disconnect():
    m = host.InputMapper({"left": 0, "top": 0, "width": 800, "height": 480})
    REC.clear()
    m.held(host.KEY_A)
    m.release()
    assert REC == [("button", True, False), ("button", False, True)], REC
    REC.clear()
    m2 = host.InputMapper({"left": 0, "top": 0, "width": 800, "height": 480})
    m2.buttons(host.KEY_A)  # an older 3DS app never sends HELD: A is a plain click
    assert REC == [("button", True, True)], REC


def test_silent_3ds_is_dropped():
    with Running(silence_timeout=2) as r:
        r.client("--silent-after", "1", seconds=6)
        assert any("went quiet" in line for line in LINES), LINES


def test_slow_wifi_keeps_lag_low():
    """On a slow link the host skips frames instead of building up seconds of lag."""
    with Running(fps=60) as r:
        r.client("--kbps-limit", "600", seconds=12)
        avg = [int(m.group(1)) for line in LINES if (m := re.search(r"shown\+ack: avg\s+(\d+) ms", line))]
        assert avg and max(avg) < 400, avg
        return f"average lag {avg} ms"


def test_very_slow_wifi():
    """300 kbps and a detailed picture: lag still doesn't build up, and the quality steps down."""
    rng = host.np.random.default_rng(1)
    pics = [host.cv2.resize(cv2_noise(rng), (800, 480)) for _ in range(30)]
    real = host.TestPatternSource.grab
    def grab(self):
        self.n += 1
        return pics[self.n % 30]
    host.TestPatternSource.grab = grab
    try:
        with Running(encoder="libx264") as r:
            r.client("--kbps-limit", "300", seconds=16)
    finally:
        host.TestPatternSource.grab = real
    avg = [int(m.group(1)) for line in LINES if (m := re.search(r"shown\+ack: avg\s+(\d+) ms", line))]
    changes = sum("quality:" in line for line in LINES)
    assert len(avg) >= 2 and max(avg) < 1100 and avg[-1] < 500 and changes, (avg, changes)
    return f"average lag {avg} ms, {changes} quality changes"


def test_quality_steps():
    """One bad second does nothing, two step down, clean seconds step back up;
    a step up that fails makes the next try wait longer."""
    q = host.Quality()
    assert not q.second(10, 20) and not q.second(30, 0) and q.level == 0
    assert not q.second(10, 20) and q.second(10, 20) and q.level == 1
    for _ in range(4):
        assert not q.second(30, 0)
    assert q.second(30, 0) and q.level == 0
    q.second(10, 20), q.second(10, 20)
    assert q.level == 1 and q.wait == 10
    for _ in range(20):
        q.second(5, 25)
    assert q.level == len(q.STEPS) - 1
    e = host.Encoder(240, 400, 30, 1500, "libx264")  # the bitrate really changes while running
    rng = host.np.random.default_rng(1)
    pics = [cv2_noise(rng) for _ in range(30)]
    size = lambda: sum(len(n) for p in pics * 2 for n in e.encode(p, False))
    full = size()
    e.ctx.bit_rate = 500_000
    size()
    low = size()
    assert low < full * 0.6, (full, low)
    return f"{full * 4 // 1000} -> {low * 4 // 1000} kbps"


def test_lost_packets_keep_full_speed():
    """Single stalls (lost Wi-Fi packets) must not halve the frame rate, as on 21 Dec; while the
    PC waits for a late picture it sends a few fillers."""
    with Running() as r:
        fps, err = fps_and_errors(r.client("--stalls", seconds=12))
        assert fps > 20 and err == 0 and not any("quality:" in line for line in LINES), (fps, err, LINES)
        c, types, end = Raw(), [], time.time() + 1  # never acknowledges a picture
        while time.time() < end:
            types.append(c.recv()[0])
        assert 0 < types.count(0x0A) < 40, types
    return f"{fps} fps"


def test_deck_pages_render():
    """Every built-in page draws; the framebuffer data has the right size."""
    import json
    import zlib
    import deck
    d = deck.Deck(json.loads(json.dumps(deck.DEFAULT_DECK)))
    for page in [*deck.DEFAULT_DECK["pages"], "colors", "player"]:
        d.page = page
        assert d.render_image().size == (320, 240), page
        assert len(zlib.decompress(d.render())) == 320 * 240 * 2, page


def test_3ds_texts_fit():
    """Every status text in the 3DS app fits on its bottom screen."""
    r = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "make_screens.py"), "--check"],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


def test_second_copy_is_refused():
    """Two copies on one port: the 3DS could reach either one. (Only Windows ever allowed it.)"""
    if not host.IS_WIN:
        return "Windows only"
    with Running() as r:
        second = host.Server(r.srv.cfg)
        try:
            second.start()
        except OSError:
            return
        second.stop()
        raise AssertionError("a second copy started on the same port")


def test_linux_second_copy_is_refused():
    """The Linux app started twice (seen after an update): the second one says so and closes."""
    if host.IS_WIN:
        return "Linux only"
    import fcntl
    conf = os.path.join(TMP, "twice", ".config", "3ds-monitor")
    os.makedirs(conf)
    with open(os.path.join(conf, "lock"), "w") as first:
        fcntl.flock(first, fcntl.LOCK_EX)
        r = subprocess.run([sys.executable, os.path.join(ROOT, "linux", "3ds-monitor-linux.py")], capture_output=True,
                           text=True, timeout=30, env={**os.environ, "HOME": os.path.join(TMP, "twice"),
                                                       "PYTHONPATH": os.path.join(ROOT, "host")})
    assert r.returncode == 1 and "already running" in r.stderr, (r.returncode, r.stderr[-500:])


def test_pin_stays_for_the_other_3ds():
    """Two 3DS are pairing and the first gives up: the second one's PIN stays on screen."""
    with Running(require_pairing=True) as r:
        shown = []
        r.srv.on_pin = shown.append
        a = Raw(1)
        a.recv()
        b = Raw(2)
        b.recv()
        a.s.close()
        time.sleep(0.5)
        assert len(shown) == 2 and all(shown), shown
        b.s.close()
        time.sleep(0.5)
        assert shown[-1] is None, shown


def test_offline_log_stays_short():
    """No network: one log line, not one a second."""
    class Offline(socket.socket):
        def sendto(self, *a): raise OSError("unreachable")
    stop, real = threading.Event(), socket.socket
    LINES.clear()
    socket.socket = Offline
    try:
        threading.Thread(target=host.beacon_loop, args=(1, stop), daemon=True).start()
        time.sleep(2.5)
    finally:
        socket.socket = real
        stop.set()
    assert sum("beacon" in s for s in LINES) == 1, LINES


def test_looking_for_the_screen_leaks_nothing():
    """Each look used to keep 2 Windows drawing handles; at 10,000 capture breaks."""
    if not host.IS_WIN:
        return "Windows only"
    import ctypes
    k32, count = ctypes.windll.kernel32, ctypes.windll.user32.GetGuiResources
    k32.GetCurrentProcess.restype = ctypes.c_void_p
    count.argtypes = (ctypes.c_void_p, ctypes.c_uint)

    def look(n):
        for _ in range(n):
            try:
                host.find_monitor({"width": 1, "height": 1}, quiet=True)
            except RuntimeError:
                pass
        return count(k32.GetCurrentProcess(), 0)
    before, after = look(1), look(50)
    assert after <= before + 5, (before, after)


def test_unused_screen_gets_extended():
    """Windows may duplicate the new screen at first; then nothing showed until Win+P, Extend."""
    real, calls, tries = host.find_monitor, [], []  # the first try finds no screen yet (slow PC)

    def find(cfg, quiet=False):
        if not calls:
            raise RuntimeError("no display")
        return "found"
    host.find_monitor = find
    try:
        t0 = time.time()
        assert host.wait_for_monitor({}, 12, extend=lambda: tries.append(1) or len(tries) > 1 and not calls.append(1)) == "found"
        assert calls == [1] and len(tries) == 2 and time.time() - t0 < 5, calls
        host.find_monitor = lambda c, quiet=False: "found"
        host.wait_for_monitor({}, 12, extend=lambda: calls.append(2))
        assert calls == [1], "changed the screens although nothing was wrong"
    finally:
        host.find_monitor = real


def test_pulling_a_frozen_window_does_not_block():
    """SELECT while the front program hangs: the 3DS must stay connected."""
    if not host.IS_WIN:
        return "Windows only"
    import ctypes
    u32, made, end = ctypes.windll.user32, [], threading.Event()
    u32.CreateWindowExW.restype = ctypes.c_void_p

    def hang():  # a window (fully transparent) whose thread never answers
        made.append(u32.CreateWindowExW(0x80080, "STATIC", "x", 0x10000000, 0, 0, 9, 9, None, None, None, None))
        end.wait(6)
    threading.Thread(target=hang, daemon=True).start()
    while not made:
        time.sleep(0.01)
    real, host.user32.GetForegroundWindow = host.user32.GetForegroundWindow, lambda: made[0]
    try:
        t = time.time()
        REAL_PULL({"left": 0, "top": 0, "width": 9, "height": 9})
        assert time.time() - t < 1, f"blocked for {time.time() - t:.1f} s"
    finally:
        host.user32.GetForegroundWindow = real
        end.set()


def test_bad_deck_entries():
    """null in a hand-edited deck.json: the button does nothing; it must not end the connection."""
    import copy
    import deck
    for key in ("icon", "label", "action"):
        for repeat in (False, True):
            cfg = copy.deepcopy(deck.DEFAULT_DECK)
            cfg["pages"]["main"][0].update({key: None, "repeat": repeat})
            d = deck.Deck(cfg)
            d.render_image()
            d.touch(1, 20, 20)
            d.touch(0, 20, 20)


def test_website_buttons_keep_your_changes():
    """Saving the website editor changes only what was edited."""
    import copy
    import deck
    import siteedit
    cfg = copy.deepcopy(deck.DEFAULT_DECK)
    page, i, _, url = siteedit.site_tiles(cfg)[0]
    cfg["pages"][page][i].update(label="A name longer than twenty letters", icon=r"img:C:\my.png", accent=True)
    siteedit.apply(cfg, siteedit.site_tiles(cfg), [("Mine", "example.com")])
    extra = cfg["pages"]["sites"][0]
    assert extra["action"] == "site:https://example.com", extra
    extra["icon"] = r"img:C:\other.png"
    before = copy.deepcopy(cfg)
    siteedit.apply(cfg, siteedit.site_tiles(cfg), siteedit.extra_sites(cfg))
    assert cfg == before, "saving without edits changed something"
    siteedit.apply(cfg, [(page, i, "New", url)], [("Renamed", "https://example.com")])
    assert cfg["pages"][page][i]["label"] == "New" and cfg["pages"][page][i]["icon"] == r"img:C:\my.png"
    assert cfg["pages"]["sites"][0]["label"] == "Renamed" and cfg["pages"]["sites"][0]["icon"] == r"img:C:\other.png"
    siteedit.apply(cfg, [(page, i, "", "netflix.com")])
    b = cfg["pages"][page][i]
    assert (b["label"], b["icon"], b["action"]) == ("Netflix", "site:netflix.com", "site:https://netflix.com"), b
    assert "sites" not in cfg["pages"]


def test_website_buttons_keep_the_rest():
    """The website editor leaves other buttons, pages and the 3DS's colours alone."""
    import copy
    import deck
    import siteedit
    link, more = siteedit.ENTRY["action"], {"label": "x", "icon": "@back", "action": "page:more"}
    note, site = {"label": "Note", "icon": "N", "action": "launch:notepad"}, {"label": "A", "icon": "a", "action": "site:https://a.com"}

    def links(cfg):
        return [(p, i) for p, btns in cfg["pages"].items() for i, b in enumerate(btns) if b and b.get("action") == link]

    def resave(cfg, extras=None):
        siteedit.apply(cfg, siteedit.site_tiles(cfg), siteedit.extra_sites(cfg) if extras is None else extras)
        return cfg
    for page in ([None] * 11 + [more], [note] + [None] * 10 + [more], [None, site, None, note] + [None] * 7 + [more]):
        cfg = copy.deepcopy(deck.DEFAULT_DECK)
        cfg["pages"]["sites"] = copy.deepcopy(page)
        cfg["pages"]["more"][0] = dict(siteedit.ENTRY)
        before = copy.deepcopy(cfg)
        assert resave(cfg) == before, "saving without edits changed something"
    resave(cfg, [("A", "https://a.com"), ("B", "b.com")])
    assert [b and b["label"] for b in cfg["pages"]["sites"]] == ["B", "A", None, "Note"] + [None] * 7 + ["x"]
    resave(cfg, [])
    assert cfg["pages"]["sites"] == [None] * 3 + [note] + [None] * 7 + [more] and links(cfg)
    try:
        resave(cfg, [(str(i), f"{i}.com") for i in range(11)])
        raise AssertionError("11 sites fitted next to another button")
    except ValueError:
        pass

    cfg = copy.deepcopy(deck.DEFAULT_DECK)  # the More page was deleted in the deck editor
    del cfg["pages"]["more"]
    cfg["pages"]["main"] = [None if b.get("action") == "page:more" else b for b in cfg["pages"]["main"]]
    resave(cfg, [("B", "b.com")])
    assert len(links(cfg)) == 1 and links(cfg)[0][0] == "main", links(cfg)
    assert cfg["pages"]["sites"][-1]["action"] == "page:main"
    resave(cfg, [])
    assert not links(cfg) and "sites" not in cfg["pages"]
    cfg["pages"]["main"] = [note] * 12
    before = copy.deepcopy(cfg)
    try:
        resave(cfg, [("B", "b.com")])
        raise AssertionError("no room for the link, but it was saved")
    except ValueError:
        assert cfg == before

    try:
        import tkinter as tk
        tk.Tk().destroy()
    except Exception as e:
        return f"window not tested: {e}"
    path = os.path.join(tempfile.mkdtemp(dir=TMP), "deck.json")
    deck.load_deck(path)

    def use(root):  # what happens while the window is open: a colour is picked on the 3DS, then Save
        deck.save_theme(path, {**deck.DEFAULT_THEME, "color1": "#ff0000"})
        bar = [w for w in root.winfo_children() if isinstance(w, tk.Frame)][-1]
        next(w for w in bar.winfo_children() if w.cget("text") == "Save").invoke()
    real, tk.Tk.mainloop = tk.Tk.mainloop, use
    saved = []
    try:
        siteedit.open_dialog(path, on_saved=lambda: saved.append(1))
    finally:
        tk.Tk.mainloop = real
    assert saved and deck.load_deck(path)["theme"]["color1"] == "#ff0000"


def test_titles_in_other_alphabets():
    """Titles use a font that has their characters; what no font has is left out, not drawn as a box."""
    import deck
    assert deck._readable(tuple(deck.LABEL_FONTS), "Plain title")[1] == "Plain title"
    found = []
    for name, text in (("Japanese", "ポケモン 第1話"), ("Korean", "한국어 노래"), ("Chinese", "中文视频"), ("emoji", "🎵🎮")):
        names, shown = deck._readable(tuple(deck.LABEL_FONTS), text)
        ok = shown == text and all(c == " " or deck._has_glyph(deck.font(names, 8), c) for c in text)
        assert ok or not host.IS_WIN, (name, shown)
        found.append(f"{name} {'ok' if ok else 'no font here'}")
    usual = tuple(deck.LABEL_FONTS)
    if not deck._has_glyph(deck.font(usual, 8), "🎵"):
        assert deck._readable(usual, "Mixed 🎵\ufe0f title") == (usual, "Mixed title")
    if not host.IS_WIN:  # other systems keep their fonts in other folders
        real, deck._FONT_DIRS = deck._FONT_DIRS, ["/nowhere"]
        deck._font_cache.clear(), deck._readable.cache_clear()
        try:
            for ch in "\u2328\u2605":
                f = deck.symbol_font(ch, 40)
                assert f and deck._has_glyph(f, ch), f"no {ch} without the usual font folders"
        finally:
            deck._FONT_DIRS = real
            deck._font_cache.clear(), deck._readable.cache_clear()
    return ", ".join(found)


def test_screen_left_on_is_switched_off():
    """The PC lost power while the 3DS was connected: at the next start the extra screen goes off."""
    if not host.IS_WIN:
        return "Windows only"
    did, real = [], sys.modules.get("vdd")
    try:
        for mode, on, want in (("connected", True, [False]), ("connected", False, []), ("off", True, [])):
            did.clear()
            sys.modules["vdd"] = types.SimpleNamespace(is_on=lambda: on, set_enabled=did.append)
            with Running(vdd=mode, test_pattern=False):
                assert did == want, (mode, on, did)
    finally:
        sys.modules.pop("vdd")
        if real:
            sys.modules["vdd"] = real


def test_uninstaller():
    """It cleans the user's own folders before asking for admin, and says so if something stays."""
    if not host.IS_WIN:
        return "Windows only"
    with open(os.path.join(ROOT, "packaging", "windows", "uninstall.bat"), encoding="ascii") as f:
        bat = f.read()
    # every command that reaches outside the two folders becomes a note in calls.txt
    bat = re.sub(r"(?m)^(if [^\n(]*? )?(powershell|schtasks|reg|choice|pause|net)\b", r'\1call "%~dp0stub.bat" \2', bat)
    for line in bat.splitlines():
        assert "stub.bat" in line or not re.search(r"^(?!rem|echo|title).*\b(powershell|schtasks|reg|choice|net) ", line), line
    for tasks_there, locked in ((True, False), (False, False), (True, True)):
        d = tempfile.mkdtemp(dir=TMP)
        app = os.path.join(d, "Local", "Programs", "3DS Monitor", "app")
        os.makedirs(app), os.makedirs(os.path.join(d, "Roaming", "3DS Monitor"))
        with open(os.path.join(d, "stub.bat"), "w") as f:
            f.write('@echo off\n>>"%~dp0calls.txt" echo %1 %2 %3 %4\nif exist "%LOCALAPPDATA%\\Programs\\3DS Monitor" (>>"%~dp0calls.txt" echo   app still there)\n'
                    'if "%1"=="choice" exit /b 2\n'
                    f'if "%1 %2"=="schtasks /query" exit /b {0 if tasks_there else 1}\nexit /b 0\n')
        with open(os.path.join(d, "uninstall.bat"), "w") as f:
            f.write(bat)
        hold = open(os.path.join(app, "x"), "w") if locked else None
        env = {**os.environ, "LOCALAPPDATA": os.path.join(d, "Local"), "APPDATA": os.path.join(d, "Roaming")}
        out = subprocess.run(["cmd", "/c", os.path.join(d, "uninstall.bat")], env=env, capture_output=True, text=True,
                             stdin=subprocess.DEVNULL, timeout=30).stdout
        if hold:
            hold.close()
        with open(os.path.join(d, "calls.txt")) as f:
            calls = f.read()
        assert os.path.exists(app) == locked and os.path.exists(os.path.join(d, "Roaming", "3DS Monitor"))
        assert "reg delete" in calls and "\nschtasks /delete" not in calls, calls  # deleting tasks is the admin's part
        assert ("Removed." in out) == (not locked and not tasks_there), out  # the stub never really deletes the tasks


def test_driver_installer():
    """The driver installer, up to where it would change Windows: download, check, settings, device."""
    if sys.platform != "win32":
        return "Windows only"
    import shutil
    import subprocess
    with tempfile.TemporaryDirectory() as d:
        os.makedirs(os.path.join(d, "a b", "display"))
        ps1 = shutil.copy(os.path.join(ROOT, "packaging", "windows", "install-driver.ps1"), os.path.join(d, "a b"))
        ours = shutil.copy(os.path.join(ROOT, "display", "vdd_settings.xml"), os.path.join(d, "a b", "display"))
        out = os.path.join(d, "driver folder")
        os.makedirs(out)
        with open(os.path.join(out, "vdd_settings.xml"), "w") as f:
            f.write("someone else's")
        for build, version in (("19045", "11.30."), ("26300", "26.12.")):  # Windows 10 needs the older driver
            r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", ps1, "-DryRun",
                                "-Dir", out, "-Build", build],
                               capture_output=True, text=True, errors="replace", timeout=60)
            if "resolve" in r.stdout or "connect" in r.stdout:
                return "skipped, no internet"
            assert r.returncode == 0, r.stdout + r.stderr
            with open(os.path.join(out, "driver", "MttVDD.inf"), "rb") as f:
                inf = f.read().replace(b"\0", b"").decode("latin-1")
            assert re.search(r"DriverVer\s*=\s*[\d/]+,\s*" + re.escape(version), inf), (build, inf[:600])
        with open(ours, "rb") as a, open(os.path.join(out, "vdd_settings.xml"), "rb") as b:
            assert a.read() == b.read()
        with open(os.path.join(out, "vdd_settings.backup.xml")) as f:
            assert f.read() == "someone else's"


def test_driver_installer_asks_once():
    """Without admin it opens itself again as admin once, never over and over (that filled a user's memory)."""
    if not host.IS_WIN:
        return "Windows only"
    import vdd
    if vdd.is_admin():
        return "skipped, runs as admin"  # it would really install
    ps1 = os.path.join(ROOT, "packaging", "windows", "install-driver.ps1")
    with open(ps1, encoding="utf-8") as f:
        assert "IsInRole('" not in f.read(), "group names are translated: German Windows has Administratoren"
    # Start-Process only runs the script again in here: still no admin, like a Windows that won't give it
    fake = """$global:n = 0
        function Read-Host { }
        function Start-Process { param($File, $Verb, [switch]$Wait, $ArgumentList)
            $global:n++
            if ($global:n -gt 3) { [Environment]::Exit(9) }
            if ($ArgumentList -match '-Elevated') { & $ps1 -Elevated } else { & $ps1 } }
        & $ps1
        Write-Output "opened $global:n" """
    r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command",
                        "$ps1 = '" + ps1.replace("'", "''") + "'\n" + fake],
                       capture_output=True, text=True, errors="replace", timeout=60)
    assert r.returncode == 0 and "opened 1" in r.stdout, (r.returncode, r.stdout, r.stderr)


def test_deck_editor_buttons():
    """The editor understands every default button, and changing one keeps what was chosen by hand."""
    import copy
    import deck
    import deckedit as de
    for page in deck.DEFAULT_DECK["pages"].values():
        for b in page:
            kind, value = de.describe(b)
            assert kind != "custom", b
            assert de.changed(b, kind, value) == b, (b, de.changed(b, kind, value))
    b = {"label": "Hand made", "icon": "@music", "action": "site:https://a.com", "accent": True}
    assert de.changed(b, "key", "ctrl+c") == {**b, "action": "key:ctrl+c"}
    b = de.changed(None, "site", "youtube.com")
    assert b == {"label": "Youtube", "icon": "site:youtube.com", "action": "site:https://youtube.com"}, b
    b = de.changed(b, "site", "netflix.com")
    assert (b["label"], b["icon"]) == ("Netflix", "site:netflix.com"), b
    assert de.changed(de.changed(None, "video", "volume:up"), "video", "media:next")["label"] == "Next"
    assert de.changed(b, "empty", "") is None and de.describe({"action": None}) == ("custom", "")
    assert de.describe({"action": "url:https://x.y"})[0] == de.describe({"action": "key:a+b"})[0] == "custom"
    for kind, value in (("site", ""), ("site", "nonsense"), ("key", "ctrl+nokey"), ("custom", "format:c"),
                        ("custom", "key:nokey"), ("launch", os.path.join(TMP, "missing.exe"))):
        try:
            de.changed(b, kind, value)
        except ValueError:
            continue
        raise AssertionError(f"accepted {kind} {value!r}")
    here = de.changed(None, "launch", f'"{TMP}"')  # Windows' "Copy as path" adds the quotes
    assert here["action"] == "launch:" + TMP, here
    cfg = copy.deepcopy(deck.DEFAULT_DECK)
    assert de.add_page(cfg, " games ", "main") == "games" and len(cfg["pages"]["games"]) == 12
    for bad in ("", "Games", "colors"):
        try:
            de.add_page(cfg, bad, "main")
        except ValueError:
            continue
        raise AssertionError(f"accepted page name {bad!r}")
    cfg["pages"]["main"][0] = de.changed(None, "page", "games")
    de.remove_page(cfg, "games")
    assert cfg["pages"]["main"][0] is None and "games" not in cfg["pages"]


def test_deck_editor_window():
    """The window itself, hidden: click, change, move, save, and a connected 3DS gets the new picture."""
    import json
    try:
        import tkinter
        tkinter.Tk().destroy()
    except Exception as e:
        return f"skipped, no window possible here ({type(e).__name__})"
    import browser
    import deck
    import deckedit as de
    real, printed = browser.IconCache, []
    browser.IconCache = lambda folder, log, on_change: FakeIcons()  # no downloads
    de.print = lambda *a, **k: printed.append(a)
    try:
        with Running(start_bottom="deck") as r:
            path = r.srv.cfg["deck_path"]
            ed = de.Editor(path)
            ed.root.withdraw()
            ed.root.report_callback_exception = lambda *e: printed.append(e)
            c = Raw(1)

            def picture():
                while True:
                    t, p = c.recv()
                    if t == host.T_BOTTOM_IMAGE:
                        return p

            def mouse(i, what):
                x0, y0, x1, y1 = ed.deck._cell(i)
                k = ed.pw / deck.W
                what(types.SimpleNamespace(x=(x0 + x1) / 2 * k, y=(y0 + y1) / 2 * k))
            first = picture()
            mouse(1, ed.press), mouse(1, ed.release)                # Hulu -> another site, typed
            ed.value.set("twitch.tv")
            assert ed.commit(quiet=True) and ed.name.get() == "Twitch"
            ed.name.set("My streams")
            mouse(1, ed.press), mouse(0, ed.move), mouse(0, ed.release)  # drag it to the first spot
            ed.pick_kind("key")                                       # and look at another kind without using it
            mouse(3, ed.press), mouse(3, ed.release)
            ed.pick_kind("empty")
            ed.root.update()
            mouse(4, ed.press), mouse(4, ed.release)
            ed.pick_kind("site")
            ed.value.set("nonsense")
            assert not ed.save() and ed.error.cget("text"), "a wrong address was saved"
            ed.value.set("")
            deck.save_theme(path, {"color1": "#112233", "color2": "#445566", "gradient": False})  # picked on the 3DS
            assert ed.dirty and ed.save() and not ed.dirty
            now = json.load(open(path, encoding="utf-8"))
            btns = now["pages"]["main"]
            assert btns[0] == {"label": "My streams", "icon": "site:twitch.tv", "action": "site:https://twitch.tv"}, btns[0]
            assert btns[1]["label"] == "YouTube" and btns[3] is None and btns[4]["label"] == "Prev", btns[:5]
            assert now["theme"]["color1"] == "#112233", "saving undid the colours picked on the 3DS"
            assert json.load(open(os.path.join(r.dir, "deck.backup.json")))["pages"] == deck.DEFAULT_DECK["pages"]
            assert printed == [("saved",)], printed
            r.srv.reload_deck()
            assert picture() != first
            ed.root.destroy()
            c.s.close()
            # each value and icon goes away with the window, on this thread
            ed.__dict__.clear()
    finally:
        browser.IconCache = real
        del de.print


def test_editor_runs_on_its_own():
    """The editor is a separate program: each save reaches the tray, and a crash only ends the editor."""
    import deckedit
    script, saves = os.path.join(TMP, "ed.py"), []
    for code, fine in (("print('saved')\nprint('saved')", True), ("print('saved')\n1/0", False)):
        saves.clear()
        with open(script, "w") as f:
            f.write(code)
        deckedit.print = lambda *a, **k: None
        assert deckedit.run_editor(script, "x", lambda: saves.append(1)) is fine
        del deckedit.print
        assert len(saves) == (2 if fine else 1)


def test_late_video_picture():
    """The video's picture arrives after its title: it still shows up."""
    import media
    m, props = media.MediaService.__new__(media.MediaService), types.SimpleNamespace(title="A", artist="", thumbnail=None)
    info = types.SimpleNamespace(playback_status=4, controls=None)
    m.__dict__.update(log=print, on_change=lambda: None, state={"now": None, "volume": None, "timeline": None},
                      available={"volume": False}, _thumb_title=None, _thumb=None,
                      _read_thumb=lambda ref, tell: ref,
                      _session=lambda: types.SimpleNamespace(
                          get_playback_info=lambda: info,
                          try_get_media_properties_async=lambda: types.SimpleNamespace(get=lambda: props)))
    m._poll()
    props.thumbnail = "picture"
    m._poll()
    assert m.state["now"]["thumb"] == "picture"


def test_desktop_button_brings_windows_back():
    """Win+D twice on a PC where Windows forgets the windows: the app brings them back itself."""
    if not host.IS_WIN:
        return "Windows only"
    code = ("import tkinter as t; r = t.Tk(); w = t.Toplevel(r)\n"
            "for i, x in enumerate((r, w)): x.title('deck test %d' % i); x.geometry('200x100+-3000+%d' % (i * 200))\n"
            "r.update(); print(int(r.wm_frame(), 16), int(w.wm_frame(), 16), flush=True); r.after(15000, r.destroy); r.mainloop()")
    p = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
    names = ("front_window", "send_chord", "open_windows")
    real, focus, front, focused = {n: getattr(host, n) for n in names}, host.user32.SetForegroundWindow, [], []
    try:
        wins = [int(x) for x in p.stdout.readline().split()]
        assert set(wins) <= set(real["open_windows"]()), "not seen as open"
        minimised = lambda: [bool(host.user32.IsIconic(h)) for h in wins]

        def win_d(vks):  # Windows: the first press minimises, the second does nothing
            if not front:
                for h in wins:
                    host.user32.ShowWindowAsync(h, 7)
            front[:] = ["WorkerW [normal]"]
            return 4, 4
        host.send_chord, host.open_windows = win_d, lambda: list(wins)
        host.front_window = lambda: front[0] if front else "Notepad [normal]"
        host.user32.SetForegroundWindow = focused.append
        host.run_action("key:win+d", None)
        time.sleep(1)
        assert minimised() == [True, True], minimised()
        host.run_action("key:win+d", None)
        time.sleep(1)
        assert minimised() == [False, False] and focused == wins[:1], (minimised(), focused)

        front.clear()
        host.run_action("key:win+d", None)
        time.sleep(1)
        front[:] = ["Shell_TrayWnd [normal]"]  # the taskbar was clicked in between
        host.run_action("key:win+d", None)
        time.sleep(1)
        assert minimised() == [False, False], "forgotten after a click on the taskbar"

        def working(vks):  # Windows: every press does its job
            show = all(minimised())
            for h in wins:
                host.user32.ShowWindowAsync(h, 4 if show else 7)
            front[:] = ["Notepad [normal]" if show else "WorkerW [normal]"]
            return 4, 4
        host.send_chord = working
        front[:] = ["Notepad [normal]"]
        for wait in (1, 0.25, 1):  # hide, show, and hide again quickly
            host.run_action("key:win+d", None)
            time.sleep(wait)
        assert minimised() == [True, True], "a quick third press was undone"
    finally:
        for n in names:
            setattr(host, n, real[n])
        host.user32.SetForegroundWindow = focus
        host._put_away.clear()
        p.kill()


@contextlib.contextmanager
def linux_desktop():
    """linux/linux_desktop.py without KDE or D-Bus, also on Windows."""
    names = ("dbus_next", "dbus_next.aio", "linux_desktop")
    real, home = {n: sys.modules.get(n) for n in names}, {k: os.environ.get(k) for k in ("HOME", "USERPROFILE")}
    os.environ.update(HOME=TMP, USERPROFILE=TMP)
    for n in names[:2]:
        sys.modules[n] = types.ModuleType(n)
    for n in ("BusType", "Message", "MessageType", "Variant"):
        setattr(sys.modules["dbus_next"], n, None)
    sys.modules["dbus_next.aio"].MessageBus = None
    sys.modules.pop("linux_desktop", None)
    sys.path.insert(0, os.path.join(ROOT, "linux"))
    try:
        import linux_desktop as ld
        yield ld
    finally:
        sys.path.remove(os.path.join(ROOT, "linux"))
        for d, was in ((sys.modules, real), (os.environ, home)):
            for k, v in was.items():
                if v is None:
                    d.pop(k, None)
                else:
                    d[k] = v


def test_linux_screen_share_refused():
    """Cancel in KDE's popup: the next connection asks again instead of crashing.
    The Desktop button uses KDE's own command; as keys only if that fails."""
    with linux_desktop() as ld:
        answers = [RuntimeError("cancelled"), RuntimeError("cancelled"), 5]

        def start(self):
            self.session = "s"
            a = answers.pop(0)
            if isinstance(a, Exception):
                raise a
            return a
        ld.Portal.start, ld.Portal.close = start, lambda self: setattr(self, "session", None)
        for _ in range(2):
            try:
                ld.start_portal()
                raise AssertionError("should have been refused")
            except RuntimeError as e:
                assert str(e) == "cancelled"
        assert ld.start_portal().fd == 5
        import asyncio
        calls, keys = [], []
        ld.Portal.key = lambda self, code, down: keys.append((code, down))
        ld.bus = lambda: types.SimpleNamespace(fire=asyncio.run)

        async def call(*a):
            calls.append(a)
            if len(calls) > 1:
                raise RuntimeError("no KDE")
        ld._call = call
        ld.send_chord([0x5B, 0x44])
        assert calls[0][3:] == ("invokeShortcut", "s", ["Show Desktop"]) and not keys, (calls, keys)
        ld.send_chord([0x5B, 0x44])
        assert keys == [(125, True), (32, True), (32, False), (125, False)], keys


def test_linux_screen_share_ends():
    """KDE ends the share while streaming: the connection ends (the 3DS then reconnects), no frozen picture."""
    import io
    with linux_desktop() as ld:
        src = object.__new__(ld.PortalSource)
        src.w, src.h, src.count, src.seen, src.ended = 2, 1, 0, 0, None
        src.proc = types.SimpleNamespace(stdout=io.BytesIO(b"\1" * 6))
        src.last = None
        src._read(types.SimpleNamespace(stdout=io.BytesIO()))  # an earlier try that ended doesn't count
        assert src.grab() is None
        src._read(src.proc)
        try:
            src.grab()
        except RuntimeError:
            return
        raise AssertionError("still shows the old picture")


def test_linux_volume():
    """Vol + stops at 100%, and Mute treats every browser stream the same way."""
    with linux_desktop() as ld:
        cmds, streams = [], []

        def run(cmd, **k):
            if "list" in cmd:
                return types.SimpleNamespace(stdout=json.dumps(streams))
            cmds.append(cmd[1:])
        ld.subprocess = types.SimpleNamespace(run=run)
        m = object.__new__(ld.MediaService)
        m.log = lambda *a: None

        def tab(i, percent, mute):
            return {"index": i, "mute": mute, "volume": {"left": {"value_percent": f"{percent}%"}},
                    "properties": {"application.name": "Firefox"}}
        for percent, want in ((50, "+5%"), (97, "+3%"), (100, "+0%"), (130, "+0%")):
            streams[:], cmds[:] = [tab(1, percent, False)], []
            m._volume("up")
            assert cmds == [["set-sink-input-volume", "1", want]], (percent, cmds)
        for mutes, want in (((True, False), "1"), ((False, False), "1"), ((True, True), "0")):
            streams[:], cmds[:] = [tab(i, 50, on) for i, on in enumerate(mutes)], []
            m._volume("mute")
            assert cmds == [["set-sink-input-mute", str(i), want] for i in (0, 1)], (mutes, cmds)


def test_admin_only_pc():
    """No normal-user mode (admin prompts off): carry on, don't start copies forever."""
    if not host.IS_WIN:
        return "Windows only"
    ld = importlib.machinery.SourceFileLoader("tray2", os.path.join(HOST, "3DS Monitor.pyw"))
    tray = importlib.util.module_from_spec(importlib.util.spec_from_loader("tray2", ld))
    ld.exec_module(tray)
    assert tray.is_admin() or not tray.can_drop_admin()  # the real call, on this PC
    did = []

    class Mutex(Exception):
        pass

    def reached():  # just before the app itself opens
        raise Mutex
    tray.print = lambda *a, **k: None
    tray.open_log = tray.admin_setup = lambda: None
    tray.is_admin = lambda: True
    tray.load_settings = lambda: {"vdd": "off"}
    tray.relaunch_unelevated = lambda: did.append("copy")
    tray.repair_autostart = reached
    tray.traceback = types.SimpleNamespace(print_exc=lambda: (did.append("app"), sys.exit())[0])
    for drop, want in ((True, ["copy"]), (False, ["app"])):
        did.clear()
        tray.can_drop_admin = lambda: drop
        try:
            tray.main()
        except SystemExit:
            pass
        assert did == want, (drop, did)


def test_restart_as_normal_user():
    """Started as admin, the installed app comes back through its shortcut (that names the right Python)."""
    if not host.IS_WIN:
        return "Windows only"
    ld = importlib.machinery.SourceFileLoader("tray3", os.path.join(HOST, "3DS Monitor.pyw"))
    tray = importlib.util.module_from_spec(importlib.util.spec_from_loader("tray3", ld))
    ld.exec_module(tray)
    ran = []
    tray.subprocess = types.SimpleNamespace(Popen=ran.append)
    menu = os.path.join(TMP, "Microsoft", "Windows", "Start Menu", "Programs")
    os.makedirs(menu, exist_ok=True)
    lnk = os.path.join(menu, "Pocket Monitor.lnk")
    open(lnk, "w").close()
    dest = os.path.join(TMP, "inst")
    for exe, want in ((os.path.join(dest, "venv", "Scripts", "pythonw.exe"), lnk),
                      (r"C:\py\pythonw.exe", os.path.join(dest, "app", "3DS Monitor.pyw"))):  # from source
        tray.HERE, tray.sys = os.path.join(dest, "app"), types.SimpleNamespace(executable=exe)
        tray.__file__ = os.path.join(dest, "app", "3DS Monitor.pyw")
        ran.clear()
        tray.relaunch_unelevated()
        assert ran == [["explorer.exe", want]], ran
    os.remove(lnk)


def test_autostart_repair():
    """The tray points "Start with Windows" back at itself if it names another copy."""
    reg = {}
    w = types.ModuleType("winreg")
    w.HKEY_CURRENT_USER = w.HKEY_LOCAL_MACHINE = w.KEY_SET_VALUE = 0
    w.REG_SZ = 1

    class Key:
        def __enter__(self): return self
        def __exit__(self, *a): pass
    w.OpenKey = lambda *a: Key()

    def query(k, n):
        if n not in reg:
            raise OSError
        return reg[n], 1
    w.QueryValueEx = query
    w.SetValueEx = lambda k, n, a, b, v: reg.__setitem__(n, v)
    real = sys.modules.get("winreg")
    sys.modules["winreg"] = w
    try:
        ld = importlib.machinery.SourceFileLoader("tray", os.path.join(HOST, "3DS Monitor.pyw"))
        tray = importlib.util.module_from_spec(importlib.util.spec_from_loader("tray", ld))
        ld.exec_module(tray)
        tray.print = lambda *a, **k: None
        assert tray.KEEP == "3DS Monitor" and tray.DATA.endswith("3DS Monitor"), "renaming these loses pairing and settings"
        good = r'"C:\py\pythonw.exe" "C:\app\host\3DS Monitor.pyw"'
        old = r'"C:\py\pythonw.exe" "C:\app\builds\x\host\3DS Monitor.pyw"'
        tray.launch_command = lambda: (r'"C:\py\pythonw.exe"', '"' + tray.HERE + r'\3DS Monitor.pyw"')
        for here, before, after in ((r"C:\app\host", old, good), (r"C:\app\host", good, good),
                                    (r"C:\app\host", None, None), (r"C:\app\builds\x\host", good, good)):
            reg.clear()
            if before:
                reg[tray.KEEP] = before
            tray.HERE = here
            tray.repair_autostart()
            assert reg.get(tray.KEEP) == after, (here, before, reg)
    finally:
        if real is not None:
            sys.modules["winreg"] = real
        else:
            del sys.modules["winreg"]


def main():
    words = [a for a in sys.argv[1:] if not a.startswith("-")]
    tests = [(n[5:], f) for n, f in globals().items() if n.startswith("test_") and callable(f)]
    tests = [t for t in tests if not words or any(w in t[0] for w in words)]
    failed = 0
    for name, fn in tests:
        t = time.time()
        try:
            note = fn()
            print(f"PASS  {name:36} {time.time() - t:5.1f} s  {note or ''}", flush=True)
        except Exception as e:
            failed += 1
            print(f"FAIL  {name:36} {time.time() - t:5.1f} s  {type(e).__name__}: {e}", flush=True)
    shutil.rmtree(TMP, ignore_errors=True)
    print(f"\n{len(tests) - failed} of {len(tests)} passed")
    os._exit(1 if failed or not tests else 0)


if __name__ == "__main__":
    main()
