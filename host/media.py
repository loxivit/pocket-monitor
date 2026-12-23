"""Firefox media + volume for the stream deck.

- Play/pause/next/prev and now-playing info: Windows' media session API
  (GlobalSystemMediaTransportControls, via the winrt packages). Firefox reports
  YouTube/Hulu playback there; we pick Firefox's session, so other apps (e.g.
  Spotify) aren't touched.
- Volume/mute: Firefox's own entry in the Windows volume mixer (pycaw), so the
  rest of the PC is unaffected.

All of this runs on one background thread (COM likes that); the deck reads the
cached state and queues actions.
"""
import datetime
import io
import queue
import sys
import threading
import time

IS_WIN = sys.platform == "win32"


def firefox_aumids():
    """Firefox registers with Windows media controls under an ID derived from its
    install folder; Firefox records those IDs in the registry (TaskBarIDs)."""
    ids = set()
    if not IS_WIN:
        return ids
    import winreg
    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(root, r"Software\Mozilla\Firefox\TaskBarIDs") as k:
                i = 0
                while True:
                    try:
                        _, data, _ = winreg.EnumValue(k, i)
                    except OSError:
                        break
                    if isinstance(data, str) and data:
                        ids.add(data.lower())
                    i += 1
        except OSError:
            pass
    return ids


class MediaService:
    def __init__(self, log, on_change=None, fallback_key=None, fallback_seek=None):
        self.log = log
        self.on_change = on_change or (lambda: None)
        self.fallback_key = fallback_key or (lambda name: None)  # plain media key if the API is missing
        self.fallback_seek = fallback_seek or (lambda delta: None)  # player keys if seeking isn't offered
        self.state = {"now": None, "volume": None, "timeline": None}
        self.available = {"media": False, "volume": False}
        self._jobs = queue.Queue()
        self._stop = threading.Event()
        self._mgr = None
        self._ff_ids = set()
        self._thumb_title = None
        self._thumb = None
        self._t = threading.Thread(target=self._run, name="media", daemon=True)
        self._t.start()

    # --- called from other threads -------------------------------------------
    def do(self, action):
        self._jobs.put(action)

    def stop(self):
        self._stop.set()
        self._jobs.put(None)

    def timeline(self):
        """(position s, duration s, can_seek) right now, or None."""
        tl = self.state.get("timeline")
        if not tl:
            return None
        pos = tl["pos"] + (time.monotonic() - tl["at"] if tl["playing"] else 0)
        return (min(max(0.0, pos), tl["dur"]) if tl["dur"] else max(0.0, pos)), tl["dur"], tl["can_seek"]

    # --- worker thread --------------------------------------------------------
    def _run(self):
        if not IS_WIN:
            return
        try:
            import comtypes
            comtypes.CoInitializeEx(0)  # multithreaded apartment, same as winrt
        except Exception as e:
            self.log(f"media: COM init: {e}")
        self._ff_ids = firefox_aumids()
        try:
            from winrt.windows.media.control import \
                GlobalSystemMediaTransportControlsSessionManager as Mgr
            self._mgr = Mgr.request_async().get()
            self.available["media"] = True
        except Exception as e:
            self.log(f"media: Windows media controls unavailable ({e}); using media keys")
        try:
            from pycaw.pycaw import AudioUtilities  # noqa: F401
            self.available["volume"] = True
        except Exception as e:
            self.log(f"media: per-app volume unavailable ({e}); volume buttons disabled")
        last_poll = 0.0
        while not self._stop.is_set():
            try:
                job = self._jobs.get(timeout=max(0.05, 1.0 - (time.time() - last_poll)))
            except queue.Empty:
                job = None
            if self._stop.is_set():
                break
            # run this job and anything else already queued (e.g. a held volume
            # button), then refresh the state once, so nothing piles up
            while job:
                try:
                    self._do(job)
                except Exception as e:
                    self.log(f"media: {job} failed: {e}")
                try:
                    job = self._jobs.get_nowait()
                except queue.Empty:
                    job = True  # remember that something ran, then stop draining
                    break
            if job or time.time() - last_poll >= 1.0:
                last_poll = time.time()
                try:
                    self._poll()
                except Exception as e:
                    self.log(f"media: poll failed: {e}")

    def _session(self):
        """Firefox's session: the playing one if several, else any Firefox one.
        If Firefox's ID isn't known, fall back to Windows' current session."""
        if not self._mgr:
            return None
        sessions = list(self._mgr.get_sessions())

        from browser import MEDIA_IDS

        def is_ff(s):  # any browser (name kept from the Firefox-only days)
            a = (s.source_app_user_model_id or "").lower()
            return a in self._ff_ids or any(w in a for w in MEDIA_IDS)

        ff = [s for s in sessions if is_ff(s)]
        for s in ff:
            if int(s.get_playback_info().playback_status) == 4:  # PLAYING
                return s
        if ff:
            return ff[0]
        return None  # never take over a non-browser app (Spotify etc.)

    def _firefox_audio(self):  # the browser's mixer entries (any browser)
        from pycaw.pycaw import AudioUtilities
        from browser import BROWSER_EXES
        out = []
        for s in AudioUtilities.GetAllSessions():
            try:  # some processes can't be inspected (access denied); skip them
                p = s.Process
                if p is not None and p.name().lower() in BROWSER_EXES:
                    out.append(s.SimpleAudioVolume)
            except Exception:
                continue
        return out

    def _do(self, action):
        kind, _, arg = action.partition(":")
        if kind == "media":
            if self._mgr is None:  # media API missing: plain media key is the best we can do
                self.fallback_key(arg)
                return
            s = self._session()
            if s is None:
                self.log("media: nothing is playing in the browser")
                return
            op = {"playpause": s.try_toggle_play_pause_async, "next": s.try_skip_next_async,
                  "prev": s.try_skip_previous_async}[arg]
            if not op().get():
                self.log(f"media: the browser ignored {arg}")
        elif kind in ("seek", "seekto"):
            tl = self.timeline() if self._mgr else None
            s = self._session() if self._mgr else None
            if kind == "seek" and (s is None or not tl or not tl[2]):
                self.fallback_seek(float(arg))  # player's own 10-second keys
                return
            if s is None or not tl:
                self.log("media: nothing to seek in the browser")
                return
            target = tl[0] + float(arg) if kind == "seek" else float(arg)
            if tl[1]:
                target = min(max(0.0, target), max(0.0, tl[1] - 1))
            if not s.try_change_playback_position_async(int(target * 10_000_000)).get():
                if kind == "seek":
                    self.fallback_seek(float(arg))
                else:
                    self.log("media: the browser didn't accept the seek")
        elif kind == "volume":
            if not self.available["volume"]:
                return
            vols = self._firefox_audio()
            if not vols:
                self.log("media: the browser isn't playing sound, nothing to change")
                return
            if arg == "mute":
                mute = not all(v.GetMute() for v in vols)
                for v in vols:
                    v.SetMute(mute, None)
            else:
                step = 0.05 if arg == "up" else -0.05
                for v in vols:
                    v.SetMasterVolume(min(1.0, max(0.0, v.GetMasterVolume() + step)), None)
                    if step > 0 and v.GetMute():
                        v.SetMute(False, None)

    def _poll(self):
        now = None
        s = self._session()
        if s is not None:
            props = s.try_get_media_properties_async().get()
            if props is not None:
                title = props.title or ""
                new = title != self._thumb_title
                if new or self._thumb is None:  # the picture can arrive after the title
                    self._thumb_title = title
                    self._thumb = self._read_thumb(props.thumbnail, new)
                info = s.get_playback_info()
                playing = int(info.playback_status) == 4
                now = {"title": title, "artist": props.artist or "", "playing": playing,
                       "thumb": self._thumb}
                try:
                    t = s.get_timeline_properties()
                    pos = t.position.total_seconds()
                    if playing and t.last_updated_time:
                        lu = t.last_updated_time
                        if lu.tzinfo is None:
                            lu = lu.replace(tzinfo=datetime.timezone.utc)
                        pos += max(0.0, (datetime.datetime.now(datetime.timezone.utc) - lu).total_seconds())
                    dur = max(0.0, (t.end_time - t.start_time).total_seconds())
                    can = bool(info.controls.is_playback_position_enabled) if info.controls else False
                    self.state["timeline"] = {"pos": pos, "at": time.monotonic(), "playing": playing,
                                              "dur": dur, "can_seek": can}
                except Exception:
                    self.state["timeline"] = None
        vol = None
        if self.available["volume"]:
            vols = self._firefox_audio()
            if vols:
                levels = [v.GetMasterVolume() for v in vols]
                vol = (max(levels), all(v.GetMute() for v in vols))
        changed = (now or {}).get("title") != (self.state["now"] or {}).get("title") or \
            (now or {}).get("playing") != (self.state["now"] or {}).get("playing") or \
            vol != self.state["volume"]
        if now is None:
            self.state["timeline"] = None
        self.state = {"now": now, "volume": vol, "timeline": self.state.get("timeline")}
        if changed:
            self.on_change()

    def _read_thumb(self, ref, tell):
        if ref is None:
            return None
        try:
            from PIL import Image
            from winrt.windows.storage.streams import DataReader
            stream = ref.open_read_async().get()
            size = int(stream.size)
            if not size:
                return None
            reader = DataReader(stream.get_input_stream_at(0))
            reader.load_async(size).get()
            data = bytes(reader.read_buffer(size))
            img = Image.open(io.BytesIO(data))
            img.load()
            return img.convert("RGB")
        except Exception as e:
            if tell:  # once per title, not every second
                self.log(f"media: thumbnail unreadable: {e}")
            return None
