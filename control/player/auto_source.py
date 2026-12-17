"""Read-only Kodi source observer for an owner-started Auto session."""

import hashlib
import json
import os
import re
import select
import sys
import time
from pathlib import Path

import engine
import immersion

_PLAYING = ("original", "enhanced")
_ITEMS = {
    "movie": "movie",
    "episode": "episode",
    "video": "video",
    "unknown": "video",
    None: "video",
}
_CODEC = re.compile(r"[a-z0-9_+.-]{1,32}")
_PROTECTION = ("encrypted", "protected", "drm", "isdrm", "isprotected")
_POLL_INTERVAL = 5
_CONFIRM_INTERVAL = 0.7
_IDLE_GRACE = 0.9
_RECONNECT_INTERVAL = 1


def tv_sender(path=Path("/run/hdmi-copy/d7-auto.json")):
    """Only forward fresh public phase and channel codes, never diagnostics or file paths."""
    try:
        report = json.loads(path.read_text())
        if not 0 <= time.monotonic() - report["at"] < 4:
            return "unknown"
        if report.get("state") == "stereo" and report.get("reason") == "JBL only selected":
            return "jbl"
        if report["state"] == "connected" and report["channels"] in (6, 8):
            width = "six" if report["channels"] == 6 else "eight"
            profile = report.get("sender_profile")
            if profile in ("standard", "dialogue", "night"):
                return width + "-" + profile
            return width
        return "checking" if report["state"] in ("qualifying","offered","starting") else "stereo"
    except (OSError, ValueError, KeyError, TypeError):
        return "unknown"


def _state(name):
    return {"state": name}


def _original_selection(player):
    """Return the private source URI, original track, codec, count and session."""
    uri = player["uri"]
    if not isinstance(uri, str) or not uri:
        raise ValueError("Kodi has not selected a file.")
    if engine.STREAM_PATTERN.fullmatch(uri):
        session = engine.session_for(uri)
        mode = session.get("mode") if isinstance(session, dict) else None
        if not isinstance(mode, str) or mode not in engine.MODES or mode == "original":
            raise ValueError("Kodi's temporary playback is not confirmed.")
        return (
            session["source"],
            session["track"],
            session.get("source_codec"),
            session.get("channels"),
            session,
        )
    audio = player["audio"] if isinstance(player["audio"], dict) else {}
    return uri, audio.get("index"), audio.get("codec"), audio.get("channels"), None


def _track_identity(uri, track):
    if type(track) is not int or not 0 <= track <= 255:
        raise ValueError("Kodi's selected track is not confirmed.")
    selection = json.dumps([engine.title_hash(uri), track], separators=(",", ":"))
    return hashlib.sha256(selection.encode()).hexdigest()[:32]


def _protected(value):
    return isinstance(value, dict) and any(value.get(key) for key in _PROTECTION)


def _confirmed_enhanced(player, session):
    match = engine.STREAM_PATTERN.fullmatch(player["uri"])
    token = match[2]
    current_audio = player["audio"]
    return (
        session.get("token") == token
        and engine.session_path(token).with_suffix(".ready").is_file()
        and isinstance(session.get("layout"), str)
        and isinstance(current_audio, dict)
        and current_audio.get("codec") == "flac"
        and type(current_audio.get("index")) is int
        and current_audio["index"] == 0
        and current_audio.get("channels") == (8 if engine.lossless_71(session) else 6)
    )


def expected_identity(player):
    """Fingerprint the original title and track for a local pre-switch comparison."""
    try:
        uri, track, _, _, _ = _original_selection(player)
        engine.approved_media(uri, for_decode=False)
        return _track_identity(uri, track)
    except immersion.ERRORS:
        return None


class Observer:
    def __init__(self, watch):
        self.watch = watch
        self._last_title = None
        self._last_content = "video"
        self._local_protection = None

    def _protected_local(self, uri, path):
        # NFS inspection and mounting belong to the existing engine switch
        # preflight. The observer only validates the approved NFS namespace.
        if not uri.startswith("/") or engine.FORMATS.get(path.suffix.lower()) != "mov":
            return False
        attributes = path.stat()
        key = (path, attributes.st_ino, attributes.st_size, attributes.st_mtime_ns)
        if self._local_protection is None or self._local_protection[0] != key:
            self._local_protection = (key, engine.mp4_is_protected(path))
        return self._local_protection[1]

    def _content(self, title, item_type, session):
        if session and session.get("content") in ("movie", "episode", "video"):
            return session["content"]
        if title == self._last_title and (session or _ITEMS[item_type] == "video"):
            return self._last_content
        content = _ITEMS[item_type]
        if not session:
            self._last_title, self._last_content = title, content
        return content

    def _available(self, player):
        try:
            engine.compatible_player(player)
            return all(
                os.access(path, os.X_OK) for path in (engine.FFMPEG, engine.MIXER)
            )
        except immersion.ERRORS:
            return False

    def snapshot(self):
        active, item = None, None

        def read(method, **parameters):
            nonlocal active, item
            result = self.watch.read(method, **parameters)
            if method == "Player.GetActivePlayers":
                if type(result) is not list or any(
                    type(row) is not dict for row in result
                ):
                    raise ValueError("Kodi active players are unconfirmed.")
                active = result
            elif method == "Player.GetItem":
                item = result["item"]
            return result

        try:
            player = engine.current_player(strict=True, reader=read)
        except immersion.ERRORS:
            self.watch.close()
            return _state("unknown")
        if not player:
            return _state("unsupported" if active else "idle")
        if type(item) is not dict or not active or len(active) != 1:
            return _state("unknown")
        item_type = item.get("type")
        if type(item_type) not in (str, type(None)):
            return _state("unknown")
        if item_type not in _ITEMS or any(
            _protected(value) for value in (item, player["audio"], player["video"])
        ):
            return _state("unsupported")

        try:
            uri, track, codec, channels, session = _original_selection(player)
        except immersion.ERRORS:
            return _state("starting")
        try:
            path = engine.approved_media(uri, for_decode=False)
            if self._protected_local(uri, path):
                return _state("unsupported")
        except immersion.ERRORS:
            return _state("unsupported")
        try:
            identity = _track_identity(uri, track)
            title = engine.title_hash(uri)
        except immersion.ERRORS:
            return _state("starting")
        if not isinstance(codec, str) or not _CODEC.fullmatch(codec.lower()):
            return _state("starting")
        codec = codec.lower()
        if codec not in engine.SUPPORTED_AUDIO and not codec.startswith("pcm_"):
            return _state("unsupported")
        if type(channels) is not int or not 1 <= channels <= 32:
            return _state("starting")

        position, duration = player["position"], player["total"]
        speed, subtitles = player["speed"], player["subtitles"]
        video = player["video"]
        if session:
            if (
                type(session.get("anchor")) is not int
                or type(session.get("duration")) is not int
                or not _confirmed_enhanced(player, session)
            ):
                return _state("starting")
            position += session["anchor"]
            duration = session["duration"]
        if (
            type(position) is not int
            or type(duration) is not int
            or not 0 <= position <= duration + 1500
            or duration <= 0
            or type(speed) is not int
            or type(subtitles) is not bool
            or not isinstance(video, dict)
            or type(video.get("index")) is not int
            or video["index"] < 0
            or not isinstance(video.get("codec"), str)
            or not video["codec"]
        ):
            return _state("starting")

        try:
            flags = read("XBMC.GetInfoBooleans", booleans=["Player.Passthrough"])
            passthrough = flags["Player.Passthrough"]
        except immersion.ERRORS:
            self.watch.close()
            return _state("unknown")
        if type(passthrough) is not bool or (session and passthrough):
            return _state("unknown")
        track_token = None
        if not session and passthrough and speed in (0, 1):
            # Both eligibility checks consume the same Kodi response on this connection.
            immersive = immersion.status_for(
                player, reader=lambda method, **params: flags
            )
            token = immersive.get("track_token")
            if isinstance(token, str) and immersion.TOKEN.fullmatch(token):
                track_token = token
        return {
            "state": "enhanced" if session else "original",
            "tv": tv_sender(),
            "continuation": bool(not session and engine.previous_stop(uri,duration)),
            "identity": identity,
            "track_token": track_token,
            "mode": session["mode"] if session else "original",
            "content": self._content(title, item_type, session),
            "speed": speed,
            "position_ms": min(position, duration),
            "duration_ms": duration,
            "codec": codec,
            "channels": channels,
            "track": track,
            "subtitles": subtitles,
            "available": self._available(player),
            "passthrough": passthrough,
        }


def _signature(value):
    result = {
        key: item
        for key, item in value.items()
        if key not in ("position_ms", "duration_ms")
    }
    if value.get("state")=="original" and value.get("track_token") and value.get("duration_ms",0)>=120000:
        # One notification beyond a possible silent studio logo. No stream of seek positions.
        result["past_intro"] = value.get("position_ms",0)>=30000
    return result


class SettledState:
    """Require a stable selection across two readings, and ignore short gaps."""

    def __init__(self):
        self.published = None
        self.candidate = None
        self.due = None

    def update(self, snapshot, now):
        signature = _signature(snapshot)
        if signature == self.published:
            self.candidate = self.due = None
            return None
        if signature != self.candidate:
            self.candidate = signature
            if snapshot["state"] in _PLAYING:
                delay = _CONFIRM_INTERVAL
            elif self.published and self.published["state"] in _PLAYING:
                delay = (
                    _IDLE_GRACE if snapshot["state"] == "idle" else _CONFIRM_INTERVAL
                )
            else:
                delay = 0
            self.due = now + delay
        if now < self.due:
            return None
        self.published = signature
        self.candidate = self.due = None
        return snapshot

    def delay(self, now):
        if self.due is not None:
            return max(0.02, self.due - now)
        return (
            _RECONNECT_INTERVAL
            if self.published and self.published["state"] == "unknown"
            else _POLL_INTERVAL
        )


def _wait(watch, seconds, *, stdin=0):
    """Wake on a Kodi notification, fallback timer, or closed controller stdin."""
    if watch.pending:
        # Drain a buffered notification on the next status request with bounded cadence.
        return not select.select([stdin], [], [], min(0.08, seconds))[0]
    readers = [stdin]
    if watch.link is not None:
        readers.append(watch.link)
    ready = select.select(readers, [], [], seconds)[0]
    if stdin in ready:
        return False
    if ready:
        return not select.select([stdin], [], [], min(0.08, seconds))[0]
    return True


def events(observer, emit, owner_open, wait, *, monotonic=time.monotonic):
    stable = SettledState()
    while owner_open():
        snapshot = observer.snapshot()
        if not owner_open():
            return
        event = stable.update(snapshot, monotonic())
        if event is not None:
            emit(event)
        if not wait(stable.delay(monotonic())):
            return


def _emit(state):
    print(json.dumps(state, separators=(",", ":"), allow_nan=False), flush=True)


def main(arguments=None):
    arguments = sys.argv[1:] if arguments is None else arguments
    if arguments not in (["events"], ["status"]):
        return 2
    watch = immersion.WatchReads()
    observer = Observer(watch)
    try:
        if arguments == ["status"]:
            _emit(observer.snapshot())
        else:
            events(
                observer,
                _emit,
                lambda: not select.select([0], [], [], 0)[0],
                lambda seconds: _wait(watch, seconds),
            )
    except (OSError, KeyboardInterrupt):
        pass
    finally:
        watch.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
