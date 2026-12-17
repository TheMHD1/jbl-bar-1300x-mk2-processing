"""Hands-free listening for the paired Kodi player, with explicit manual priority.

All device writes share the bridge locks. A format event may trigger one selection.
Only Kodi and its player handle the source name. No microphone is used here.
"""

import asyncio
from contextlib import suppress
import json
import logging
import os
from pathlib import Path
import re
from subprocess import SubprocessError
import tempfile

import bar
import immersive
import native
import playback
import ugoos
from auto_hold import AutoHold
from player.immersion_formats import DESCRIPTIONS

LOG = logging.getLogger("jbl.auto")
ID = re.compile(r"[0-9a-f]{32}")
DECODED = frozenset(("flac", "aac", "aac_latm", "mp2", "mp3", "opus", "alac", "vorbis"))
TV = {
    "jbl": "JBL only",
    "six": "TV sender connected in 5.1.",
    "eight": "TV sender connected in 7.1.",
    "checking": "TV sender is checking playback.",
    "stereo": "TV stereo fallback selected.",
    "unknown": "TV sender unconfirmed.",
}
for _prefix, _width in (("six", "5.1"), ("eight", "7.1")):
    for _profile in ("standard", "dialogue", "night"):
        TV[_prefix + "-" + _profile] = "TV sender · " + _width + " · " + _profile.title()
IDLE = "Start a video in Kodi. Auto chooses the audio."
OFF = "Your manual controls are available."
MANUAL = "Your choice takes priority until the title or audio track changes."
ERROR = "The current sound was kept. Check the JBL input and Kodi playback."
ROOT = "cd " + playback.ROOT + " && exec python3 -B auto_source.py "
ENHANCED_NAMES = {"clear": "PureVoice 2.0 + SmartDetails", "surround-plus": "Surround Plus", "cinema-plus": "Cinema Plus"}


def valid_event(row):
    """Accept finite playback facts only. Do not forward metadata to either UI."""
    if type(row) is not dict:
        raise ValueError("Invalid Kodi reply")
    state = row.get("state")
    if state in ("unknown", "idle", "unsupported", "starting"):
        return dict(state=state)
    if (
        state not in ("original", "enhanced")
        or type(row.get("identity")) is not str
        or not ID.fullmatch(row["identity"])
        or type(row.get("codec")) is not str
        or not re.fullmatch("[a-z0-9_+.-]{1,32}", row["codec"])
        or row.get("mode") not in playback.MODES
        or (row["mode"] == "original") != (state == "original")
        or type(row.get("available")) is not bool
        or type(row.get("passthrough")) is not bool
        or type(row.get("continuation", False)) is not bool
        or row.get("content") not in ("video", "episode", "movie")
        or any(type(row.get(key)) is not int for key in ("position_ms", "duration_ms", "channels", "speed"))
        or not 0 <= row["position_ms"] <= row["duration_ms"]
        or row["duration_ms"] <= 0
        or not 1 <= row["channels"] <= 32
    ):
        raise ValueError("Unconfirmed Kodi playback")
    token = row.get("track_token")
    if token is not None and (
        type(token) is not str
        or not ID.fullmatch(token)
        or state != "original"
        or not row["passthrough"]
        or row["codec"] not in DESCRIPTIONS
    ):
        raise ValueError("Unconfirmed audio format")
    fields = (
        "state",
        "identity",
        "mode",
        "available",
        "passthrough",
        "content",
        "position_ms",
        "duration_ms",
        "channels",
        "speed",
        "codec",
        "track_token",
    )
    return {k: row.get(k) for k in fields} | {
        "tv": row.get("tv") if row.get("tv") in TV else "unknown",
        "continuation": row.get("continuation", False),
    }


def pick(row):
    if row["state"] != "original" or row["speed"] != 1:
        return "wait"
    if row.get("continuation"):
        return "continue"
    # An explicit passthrough label or a lossless/object format always wins
    # over a possible PCM enhancement. Only the positive PCM allowlist restarts.
    if row["track_token"] and row["duration_ms"] - row["position_ms"] >= 12000:
        return "match"
    if row["passthrough"] or row["codec"] in DESCRIPTIONS:
        return "keep"
    if (
        row["available"]
        and row["channels"] in (1, 2, 6, 8)
        and row["duration_ms"] >= 45000
        and row["duration_ms"] - row["position_ms"] >= 20000
        and (row["codec"] in DECODED or row["codec"].startswith("pcm_"))
    ):
        return "enhance"
    return "keep"


def mode_for(state, channels=None):
    if channels == 1:
        return "clear"
    sides = {
        r.get("channel")
        for r in state.get("rears", [])
        if r.get("status") == "online" and r.get("docked") is False
    }
    return "surround-plus" if {"left", "right"} <= sides else "cinema-plus"


def fresh():
    return valid_event(json.loads(ugoos.run(ROOT + "status", timeout=7)))


def enabled_value(path):
    try:
        value = json.loads(path.read_text())
        if type(value) is dict and value.get("version") == 1 and type(value.get("enabled")) is bool:
            return value["enabled"]
        raise ValueError()
    except FileNotFoundError:
        return False


class Listening:
    def __init__(self, controller, lock, folder, *, bar_lock=bar.lock):
        self.c = controller
        self.lock = lock
        self.bar_lock = bar_lock
        self.dir = Path(folder)
        self.cfg = self.dir / "listening-auto.json"
        self.hold = AutoHold(self.dir / "auto-hold.json")
        self.enabled = False
        self.problem = False
        try:
            self.enabled = enabled_value(self.cfg)
        except (OSError, ValueError):
            self.problem = True
        self.clock = 0
        self.last = None
        self.done = self.manual = None
        self.quiet_intro = None
        self.phase = "off"
        self.label = "Auto off"
        self.detail = OFF
        self.tv = "TV follows Kodi independently."
        self.tv_disabled = False
        self.changed = asyncio.Event()
        self.reader = self.worker = None
        self.closing = False
        self.ready = False
        self.observed = None
        self.swapping = False
        self.bind_next_selection = False
        self.updating_hold = False
        if self.problem:
            self.detail = "The saved Auto preference needs review."
        elif self.enabled:
            self.show("starting", "Connecting to Kodi", IDLE)

    def status(self):
        return dict(
            enabled=self.enabled,
            phase=self.phase,
            label=self.label,
            detail=self.detail,
            tv="JBL only" if self.tv_disabled else self.tv,
            hold="Checking Kodi’s HDMI setting…" if self.updating_hold else self.hold.status(),
            needs_resolution=False if self.updating_hold else self.hold.needs_resolution,
        )

    def show(self, phase, label, detail):
        self.phase, self.label, self.detail = phase, label, detail

    def _save(self, enabled):
        with tempfile.NamedTemporaryFile(dir=self.dir, mode="w", delete=False) as handle:
            tmp = Path(handle.name)
            try:
                json.dump(dict(version=1, enabled=enabled), handle)
                handle.flush()
                os.fsync(handle.fileno())
                tmp.replace(self.cfg)
            finally:
                tmp.unlink(missing_ok=True)
        self.enabled = enabled
        self.problem = False

    def _observe(self):
        if self.reader is None or self.reader.done():
            self.reader = asyncio.create_task(self._read(), name="Kodi playback notifications")

    async def start(self):
        self.worker = asyncio.create_task(self._worker(), name="JBL listening selection")
        if self.enabled or self.hold.pending:
            self._observe()

    async def close(self):
        self.closing = True
        self.clock += 1
        self.changed.set()
        await self._stop_reader()
        # Finish in-flight device transactions before the bridge releases sessions.
        if self.worker is not None:
            await self.worker

    async def _stop_reader(self):
        if self.reader is not None:
            self.reader.cancel()
            with suppress(asyncio.CancelledError):
                await self.reader
            self.reader = None

    async def _read(self):
        delay = 1
        while not self.closing:
            process = None
            try:
                process = await asyncio.create_subprocess_exec(
                    *ugoos.ssh_args(),
                    ROOT + "events",
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL,
                    limit=4096,
                )
                while line := await process.stdout.readline():
                    row = valid_event(json.loads(line))
                    self.event(row)
                    delay = 1
            except (OSError, ValueError, TypeError):
                pass
            finally:
                if process is not None:
                    process.stdin.close()
                    if process.returncode is None:
                        with suppress(ProcessLookupError):
                            process.terminate()
                        try:
                            await asyncio.wait_for(process.wait(), 3)
                        except asyncio.TimeoutError:
                            with suppress(ProcessLookupError):
                                process.kill()
                            await process.wait()
            if self.closing:
                return
            self.event(dict(state="unknown"))
            await asyncio.sleep(delay)
            delay = min(20, delay * 2)

    def event(self, row):
        """Coalesce activity during a slow analysis. A stale selection never commits."""
        if self.closing:
            return
        old = self.last or {}
        ident = row.get("identity")
        kind = row["state"]
        previous = old.get("identity")
        self.last = row
        if ident and ident != self.observed:
            self.clock += 1
            self.observed = ident
            self.done = self.manual = None
            self.quiet_intro = None
        if ident and self.bind_next_selection:
            self.bind_next_selection = False
            self.done = self.manual = ident
        if kind == "idle" and not self.swapping:
            self.clock += 1
            self.observed = self.done = self.manual = None
            self.quiet_intro = None
            self.bind_next_selection = False
            self.tv = "TV follows Kodi playback."
        elif kind in ("unknown", "unsupported"):
            self.clock += 1
            self.tv = "TV sender unconfirmed."
        elif ident:
            self.tv = "TV copy paused." if row.get("speed") == 0 else TV[row.get("tv", "unknown")]
        # Don't surprise someone who was already watching during a service restart.
        if not self.ready and kind in ("original", "enhanced", "idle", "unsupported"):
            self.ready = True
            if ident and row["position_ms"] > 18000:
                self.done = ident
                if self.enabled:
                    self.show("original", "Current playback kept", "Auto will start with the next title.")
        if kind == "enhanced":
            self.done = ident
        if previous == ident and ident and old.get("speed") != row.get("speed"):
            self.clock += 1
        self.changed.set()

    def manual_locked(self):
        """A successful user action supersedes this selection, including pending work."""
        if not self.enabled:
            return
        self.clock += 1
        if self.observed:
            self.done = self.manual = self.observed
            self.show("manual", "Manual choice", MANUAL)

    async def manual_confirmed_locked(self):
        """Bind a successful command to the track that actually finished opening."""
        if not self.enabled:
            return
        self.clock += 1
        try:
            row = await asyncio.to_thread(fresh)
        except (OSError, ValueError, SubprocessError, RuntimeError, TypeError):
            row = self.last or {"state": "unknown"}
        if row.get("identity"):
            self.event(row)
        elif row.get("state") == "idle":
            self.event(row)
            return
        elif row.get("state") in ("unknown", "starting"):
            self.bind_next_selection = True
        self.manual_locked()

    async def _hold_locked(self):
        if not self.problem and not self.c.pause.status()["active"]:
            await self._hold_call(self.hold.reconcile, self.enabled)

    async def _hold_call(self, callback, *args, **kwargs):
        # A preparing receipt only represents uncertainty after the write
        # finishes. Avoid offering recovery to a second UI during a live write.
        self.updating_hold = True
        task = asyncio.create_task(asyncio.to_thread(callback, *args, **kwargs))
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            with suppress(Exception):
                await asyncio.shield(task)
            raise
        finally:
            self.updating_hold = False

    async def resolve_locked(self, choice):
        if self.enabled or self.c.pause.status()["active"] or not self.hold.needs_resolution:
            raise native.Conflict("Turn Auto off and refresh the HDMI hold status.")
        if choice not in ("restore", "keep"):
            raise ValueError("Choose Restore 10 minutes or Keep Kodi setting.")
        await self._hold_call(self.hold.resolve, choice, enabled=self.enabled)
        if not self.hold.pending:
            await self._stop_reader()

    async def set_locked(self, value):
        if type(value) is not bool:
            raise ValueError("Choose Auto on or off.")
        if self.enabled == value and not self.problem:
            return
        if value and self.c.pause.status()["active"]:
            raise native.Conflict("Finish the current Long pause session before turning on Auto.")
        if value:
            observed = await asyncio.to_thread(fresh)
            if observed["state"] == "unknown":
                raise native.Conflict("Wait for Kodi playback to settle.")
        else:
            active = self.c.immersive.status()
            if active["active"] and active["summary"].get("automatic"):
                reply = await self.c.immersive.release_locked()
                if not reply["ok"]:
                    raise native.Conflict("The previous JBL curve still needs to be restored.")
        self._save(value)
        self.clock += 1
        self.done = self.manual = None
        self.quiet_intro = None
        self.bind_next_selection = False
        self.ready = True
        self.show(
            "changing", "Turning Auto on" if value else "Turning Auto off", "Checking Kodi’s HDMI setting."
        )
        await self._hold_locked()
        if value:
            self.show("ready", "Auto ready", IDLE)
            self.event(observed)
        else:
            self.show("off", "Auto off", OFF)
            self.tv = "TV follows Kodi independently."
        if value or self.hold.pending:
            self._observe()
        else:
            await self._stop_reader()

    def _same(self, ident, epoch):
        row = self.last or {}
        return (
            not self.closing
            and self.enabled
            and epoch == self.clock
            and row.get("identity") == ident
            and row.get("speed") == 1
            and row.get("state") == "original"
            and self.manual != ident
        )

    def _clear_for_audio(self):
        self.c.immersive.assert_idle_locked()
        if (
            self.c.voice.warning
            or self.c.pause.status()["active"]
            or any(
                (self.dir / f).exists()
                for f in ("voice-session.json", "pending-eq.json", "transaction.json", "pending-rear.json")
            )
        ):
            raise native.Conflict("Finish restoring the previous sound first.")

    async def _worker(self):
        while not self.closing:
            await self.changed.wait()
            self.changed.clear()
            if self.closing:
                break
            try:
                await self._select()
            except Exception as exc:
                LOG.warning("Listening selection ended (%s)", type(exc).__name__)
                if self.enabled and self.phase in ("waiting", "analyzing", "switching"):
                    self.show("original", "Original audio", ERROR)

    async def _select(self):
        row = self.last or {}
        if row.get("state") == "idle":
            async with self.lock:
                if (self.last or {}).get("state") != "idle" or self.closing:
                    return
                await self._hold_locked()
                if not self.enabled and not self.hold.pending:
                    await self._stop_reader()
                elif self.enabled:
                    self.show("ready", "Auto ready", IDLE)
            return
        if not self.enabled:
            return
        kind = row.get("state")
        if kind == "unknown":
            self.show("unknown", "Waiting for Kodi", "Auto will reconnect when Kodi is available.")
            return
        if kind == "unsupported":
            self.show("original", "Original audio", "This source stays on Kodi’s own audio path.")
            return
        if kind == "starting":
            return
        ident, epoch = row["identity"], self.clock
        if ident == self.manual:
            self.show("manual", "Manual choice", MANUAL)
            return
        if kind == "enhanced":
            self._show_mix(row["mode"], row["channels"])
            return
        if self.done == ident:
            if self.phase in ("unknown", "waiting", "analyzing"):
                active = self.c.immersive.status()
                if active["active"] and active["summary"].get("automatic"):
                    self.show(
                        "matched",
                        DESCRIPTIONS.get(row["codec"], "Original audio"),
                        "Immersive Match is active. The previous EQ returns when the track ends.",
                    )
                else:
                    self.show(
                        "original",
                        DESCRIPTIONS.get(row["codec"], "Original audio"),
                        "Kodi is playing the original soundtrack.",
                    )
            return
        if self.quiet_intro == ident and row.get("position_ms", 0) < 30000:
            return
        if row.get("speed") != 1:
            self.show("waiting", "Playback paused", "Auto will check the soundtrack when playback resumes.")
            return
        self.show("waiting", "Checking playback", "Confirming the selected track and the HDMI format.")
        # Let the receiver and the outgoing session settle. A changing source
        # loses eligibility immediately, long before an EQ or player write.
        await asyncio.sleep(1.0)
        if not self._same(ident, epoch):
            return
        row = self.last
        choice = pick(row)
        if choice == "wait":
            return
        label = DESCRIPTIONS.get(row["codec"], "Original audio")
        if choice == "continue":
            self.done = ident
            self.show(
                "original",
                label,
                "An enhanced stopping point is available. Choose Continue enhanced to use it.",
            )
            return
        if choice == "keep":
            if row["passthrough"] and row["codec"] in DESCRIPTIONS and not row["track_token"]:
                # Carrier confirmation often trails the first Kodi event.
                self.show("original", label, "Waiting for the HDMI carrier. Original audio continues.")
                return
            self.done = ident
            self.show("original", label, "Kodi keeps this track on its original audio path.")
            return
        for delay in (0, 1.25, 2.0):
            if delay:
                await asyncio.sleep(delay)
            if not self._same(ident, epoch):
                return
            async with self.lock:
                if not self._same(ident, epoch):
                    return
                with self.bar_lock():
                    try:
                        self._clear_for_audio()
                        s = await self.c.state()
                        native.require_target(s["device"])
                        if (
                            s["input"] != "HDMI1"
                            or s["personal"] != "off"
                            or s["muted"] is not False
                            or not 1 <= s["level"] <= 12
                        ):
                            self.done = ident
                            self.show(
                                "original",
                                label,
                                "Auto requires HDMI 1, unmuted volume 1 to 12 and Personal Listening off.",
                            )
                            return
                        if choice == "match":
                            current = await asyncio.to_thread(playback.status)
                            track = current.get("immersive") or {}
                            if current.get("mode") != "original" or row["track_token"] != track.get(
                                "track_token"
                            ):
                                continue
                            immersive.scope(s, track)
                        else:
                            current = await asyncio.to_thread(fresh)
                            if current.get("identity") != ident or pick(current) != "enhance":
                                continue
                    except (native.Conflict, ValueError, RuntimeError, OSError):
                        continue
                    if not self._same(ident, epoch):
                        return
                    if choice == "enhance":
                        self.done = ident
                        await self._enhance_locked(ident, s, current["channels"])
                        return
                    self.show(
                        "analyzing",
                        label,
                        "Matching the seven-band JBL EQ while the original soundtrack plays.",
                    )
                    break
        else:
            if self._same(ident, epoch):
                self.done = ident
                self.show("original", label, ERROR)
            return
        # Release both locks while the player measures. Revalidate before committing.
        try:
            gains, summary = await asyncio.to_thread(immersive.match, s, track)
        except (ValueError, RuntimeError, OSError):
            if self._same(ident, epoch):
                self.done = ident
                self.show("original", label, "No reliable EQ match. The original soundtrack continues.")
            return
        async with self.lock:
            if not self._same(ident, epoch):
                return
            if (
                summary.get("result") == "insufficient_signal"
                and row["duration_ms"] >= 120000
                and row["position_ms"] < 20000
                and self.quiet_intro != ident
            ):
                self.quiet_intro = ident
                self.show(
                    "waiting", label, "Quiet opening. Auto will check again after 30 seconds of playback."
                )
                return
            self.done = ident
            with self.bar_lock():
                self._clear_for_audio()
                reply = await self.c.immersive.adopt_locked(
                    s, row["track_token"], gains, {**summary, "automatic": True}
                )
                if reply.get("active"):
                    self.show(
                        "matched",
                        label,
                        "Immersive Match is active. The previous EQ returns when the track ends.",
                    )
                elif summary.get("result") == "already_close":
                    self.show("original", label, "The current JBL EQ already fits this passage.")
                else:
                    self.show("original", label, "The sample was too quiet to adjust the JBL EQ.")

    def _show_mix(self, mode, channels):
        detail = "Voice and detail processing on Ugoos. Multichannel PCM goes to the JBL."
        if mode == "clear" and channels == 1:
            detail = "Mono stays in the center. The Ugoos enhances speech and quiet details."
        self.show("enhanced", ENHANCED_NAMES.get(mode, "Enhanced audio"), detail)

    async def _enhance_locked(self, ident, state, channels):
        mode = mode_for(state, channels)
        self.show("switching", "Preparing the mix", "Kodi will reopen this video once with processed audio.")
        self.swapping = True
        try:
            play = lambda: asyncio.to_thread(playback.switch, mode, state["level"], expected=ident)
            result = await self.c.voice.listen_locked(mode, state, play)
            if not result.get("ok"):
                raise ValueError("Kodi did not accept the mix.")
            self._show_mix(mode, channels)
        finally:
            self.swapping = False
            if (self.last or {}).get("state") == "idle":
                self.event(self.last)
