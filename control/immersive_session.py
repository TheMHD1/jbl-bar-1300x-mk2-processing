"""Reversible native seven-band EQ for an explicit Immersive Match request."""

import asyncio
from contextlib import suppress
import json
import math
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile

import bar
import native
import tune


_IDENTITY = re.compile(r"[a-f0-9]{32}")
_FIELDS = {"version", "identity", "before", "after", "summary"}
_CHECK_TIMEOUT = 15
_WATCH_TIMEOUT = 12 * 3600 + 60
_FILE_WARNING = "Immersive Match restore is pending. The saved EQ record is unavailable."
_BAR_WARNING = "Immersive Match restore is pending. The bar EQ could not be confirmed."
_SOURCE_WARNING = "Immersive Match restore is pending. Use HDMI 1 at volume 1 to 12 with Personal Listening off."
_WAIT_WARNING = "Immersive Match restore is pending. Playback end could not be confirmed."
_MANUAL_WARNING = "Immersive Match ended. Your newer EQ setting was kept."


def _safe_scope(state):
    return (
        state.get("input") == "HDMI1"
        and type(state.get("level")) is int
        and 1 <= state["level"] <= 12
        and state.get("personal") == "off"
    )


def _custom_curve(state):
    equalizer = state["eq"]
    if equalizer.get("active") != "0" or equalizer.get("frequencies") != bar.CENTER:
        raise ValueError("Choose the seven-band Customize EQ before using Immersive Match.")
    return list(tune.validate(equalizer["gains"]))


def _validate_delta(before, after):
    tune.validate(before)
    tune.validate(after)
    if before[0] != after[0] or after[1] > before[1]:
        raise ValueError("Immersive Match keeps 125 Hz fixed and may only cut 250 Hz.")
    if any(abs(a - b) > 1.5 for a, b in zip(after, before)):
        raise ValueError("Immersive Match can move a band by at most 1.5 dB.")


def _validate_summary(summary, identity):
    if type(summary) is not dict:
        raise ValueError("Immersive Match summary must be a JSON object.")
    try:
        encoded = json.dumps(summary, allow_nan=False)
    except (TypeError, ValueError, OverflowError):
        raise ValueError("Immersive Match summary must be JSON-safe.") from None
    if len(encoded) > 4096 or identity in encoded:
        raise ValueError("Immersive Match summary contains unsupported data.")
    return json.loads(encoded)


class ImmersiveSession:
    """The bridge holds LIMIT and bar.lock for all methods ending in _locked.

    Call recover and close outside the locks. The remote callbacks only read
    playback state. The manifest's applied curve is the restore precondition.
    """

    def __init__(self, limit, bar_lock, get_device, path, wait, check, *, read_bar=None, change_eq=None):
        self._limit = limit
        self._bar_lock = bar_lock
        self._get_device = get_device
        self._path = Path(path)
        self._wait = wait
        self._check = check
        self._read_bar = read_bar or bar.read
        self._change_eq = change_eq or tune.change_eq
        self._record = None
        self._blocked = False
        self._watcher = None
        self.warning = None

    def status(self):
        summary = self._record["summary"] if self._record else {}
        return {
            "active": self._record is not None or self._blocked,
            "warning": self.warning,
            "summary": json.loads(json.dumps(summary)),
        }

    def _result(self, ok):
        return {"ok": ok, **self.status()}

    def _load_locked(self):
        try:
            value = json.loads(self._path.read_text())
        except FileNotFoundError:
            self._record = None
            self._blocked = False
            return None
        if (
            type(value) is not dict
            or set(value) != _FIELDS
            or type(value["version"]) is not int
            or value["version"] != 1
            or type(value["identity"]) is not str
            or not _IDENTITY.fullmatch(value["identity"])
        ):
            raise ValueError("Invalid Immersive Match restore record.")
        _validate_delta(value["before"], value["after"])
        if value["before"] == value["after"]:
            raise ValueError("Invalid Immersive Match restore curve.")
        _validate_summary(value["summary"], value["identity"])
        self._record = value
        self._blocked = False
        return value

    def _read_record_locked(self):
        try:
            return self._load_locked()
        except (OSError, ValueError, TypeError):
            self._blocked = True
            self.warning = _FILE_WARNING
            return None

    def _save_locked(self, record):
        with NamedTemporaryFile(mode="w", dir=self._path.parent, delete=False) as file:
            temporary = Path(file.name)
            try:
                json.dump(record, file, allow_nan=False)
                file.flush()
                os.fsync(file.fileno())
                temporary.replace(self._path)
                self._record = record
                directory = os.open(self._path.parent, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
            finally:
                temporary.unlink(missing_ok=True)

    def _cancel_watch(self):
        watcher, self._watcher = self._watcher, None
        if watcher is not None and watcher is not asyncio.current_task():
            watcher.cancel()
        return watcher

    def _clear_locked(self, warning=None):
        try:
            self._path.unlink(missing_ok=True)
        except OSError:
            self.warning = _FILE_WARNING
            return False
        self._record = None
        self._blocked = False
        self.warning = warning
        self._cancel_watch()
        return True

    def assert_idle_locked(self):
        if self._read_record_locked() is not None or self._blocked:
            raise native.Conflict("Return from Immersive Match before changing sound settings.")

    async def _confirmed(self, identity):
        try:
            return await asyncio.wait_for(self._check(identity), _CHECK_TIMEOUT) is True
        except Exception:
            return None

    async def _snapshot(self, device):
        state = await self._read_bar(device)
        native.require_target(state["device"])
        return state

    async def _write(self, device, before, after):
        operation = asyncio.create_task(self._change_eq(device, list(before), list(after)))
        try:
            return await asyncio.shield(operation)
        except asyncio.CancelledError:
            while not operation.done():
                try:
                    await asyncio.shield(operation)
                except asyncio.CancelledError:
                    continue
                except Exception:
                    break
            if not operation.cancelled():
                operation.exception()
            raise

    def _observe_locked(self, state, record):
        """Return True if a restore still owns the EQ, False if it has ended, or None if pending."""
        if state.get("input") != "HDMI1":
            self.warning = _SOURCE_WARNING
            return None
        equalizer = state["eq"]
        if equalizer.get("frequencies") != bar.CENTER or type(equalizer.get("active")) is not str:
            self.warning = _BAR_WARNING
            return None
        if equalizer["active"] != "0":
            return False if self._clear_locked(_MANUAL_WARNING) else None
        gains = equalizer["gains"]
        if (
            type(gains) is not list
            or len(gains) != 7
            or any(type(gain) not in (int, float) or not math.isfinite(gain) for gain in gains)
        ):
            self.warning = _BAR_WARNING
            return None
        if gains == record["before"]:
            return False if self._clear_locked() else None
        if gains != record["after"]:
            return False if self._clear_locked(_MANUAL_WARNING) else None
        if not _safe_scope(state):
            self.warning = _SOURCE_WARNING
            return None
        return True

    async def _restore_locked(self):
        record = self._read_record_locked()
        if record is None:
            return not self._blocked
        try:
            device = await self._get_device()
            snapshot = await self._snapshot(device)
            owned = self._observe_locked(snapshot, record)
        except Exception:
            self.warning = _BAR_WARNING
            return False
        if owned is not True:
            return owned is False
        try:
            await self._write(device, record["after"], record["before"])
        except Exception:
            self.warning = _BAR_WARNING
            with suppress(Exception):
                snapshot = await self._snapshot(device)
                if self._observe_locked(snapshot, record) is False:
                    return True
            return False
        return self._clear_locked()

    def _start_watch_locked(self, record):
        if self._watcher is None:
            self._watcher = asyncio.create_task(self._watch(record), name="jbl-immersive-restore")

    async def _watch(self, record):
        task = asyncio.current_task()
        try:
            try:
                reply = await asyncio.wait_for(self._wait(record["identity"]), _WATCH_TIMEOUT)
            except Exception:
                reply = None
            async with self._limit:
                if self._watcher is not task:
                    return
                try:
                    with self._bar_lock():
                        if self._read_record_locked() != record:
                            return
                        if isinstance(reply, dict) and reply.get("ended") is True:
                            await self._restore_locked()
                        else:
                            self.warning = _WAIT_WARNING
                except BlockingIOError:
                    self.warning = _BAR_WARNING
        finally:
            if self._watcher is task:
                self._watcher = None

    async def adopt_locked(self, state, identity, gains, summary):
        self.assert_idle_locked()
        if type(identity) is not str or not _IDENTITY.fullmatch(identity):
            raise ValueError("Immersive playback identity is unavailable.")
        if not _safe_scope(state) or state.get("muted") is not False:
            raise ValueError("Use HDMI 1 at volume 1 to 12, unmuted, with Personal Listening off.")
        before = _custom_curve(state)
        after = list(tune.validate(gains))
        _validate_delta(before, after)
        summary = _validate_summary(summary, identity)

        device = await self._get_device()
        observed = await self._snapshot(device)
        if (
            not _safe_scope(observed)
            or observed.get("muted") is not False
            or _custom_curve(observed) != before
            or native.fingerprint(state) != native.fingerprint(observed)
            or state.get("stream") != observed.get("stream")
            or state.get("height") != observed.get("height")
            or state.get("sync") != observed.get("sync")
        ):
            raise native.Conflict("The bar changed. Refresh Immersive Match before applying.")
        if await self._confirmed(identity) is not True:
            raise native.Conflict("The original playback track or carrier could not be confirmed.")
        self.warning = None
        if before == after:
            return {**self._result(True), "summary": summary}

        record = {"version": 1, "identity": identity, "before": before, "after": after, "summary": summary}
        self._save_locked(record)
        try:
            await self._write(device, before, after)
            confirmed = await self._confirmed(identity)
        except asyncio.CancelledError:
            self._start_watch_locked(record)
            raise
        except Exception:
            await self._restore_locked()
            raise
        if confirmed is False:
            await self._restore_locked()
            raise native.Conflict("Playback changed during Immersive Match. Refresh before trying again.")
        if confirmed is None:
            self.warning = _WAIT_WARNING
        self._start_watch_locked(record)
        return self._result(True)

    async def release_locked(self):
        self._cancel_watch()
        return self._result(await self._restore_locked())

    async def recover(self):
        async with self._limit:
            try:
                with self._bar_lock():
                    record = self._read_record_locked()
                    if record is None:
                        return
                    try:
                        device = await self._get_device()
                        if self._observe_locked(await self._snapshot(device), record) is False:
                            return
                    except Exception:
                        self.warning = _BAR_WARNING
                    self._start_watch_locked(record)
            except BlockingIOError:
                self.warning = _BAR_WARNING

    async def close(self):
        watcher = self._cancel_watch()
        if watcher is not None:
            with suppress(asyncio.CancelledError):
                await watcher
