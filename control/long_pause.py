"""A single owner-selected Kodi playback session with an idle-only keepalive change."""

import asyncio
from contextlib import suppress
import json
import os
from pathlib import Path
import re
import secrets
from tempfile import NamedTemporaryFile
import time

import immersive
import keepalive
from native import Conflict


WINDOW = 600
WARNING = "Check Long pause in the Kodi remote. The previous ten-minute setting is pending."
READ_ERROR = "The Long pause record is unreadable. Check Keep audio device alive in Kodi."
MANUAL = "Your newer Kodi keepalive setting was kept."


async def durable_change(expected, new):
    """Complete a verified change before allowing another request to acquire the controller lock."""
    operation = asyncio.create_task(asyncio.to_thread(keepalive.idle_change, expected, new))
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


class LongPause:
    def __init__(self, limit, path, *, watch=immersive.wait_hold, clock=time.time):
        self.limit = limit
        self.path = Path(path)
        self.wait = watch
        self.clock = clock
        self.record = None
        self.warning = None
        self.blocked = False
        self.task = None

    def status(self):
        r = self.record or {}
        return {
            "active": bool(r) or self.blocked,
            "phase": r.get("phase", "off"),
            "id": r.get("id"),
            "warning": self.warning,
        }

    def save(self, r):
        with NamedTemporaryFile(mode="w", dir=self.path.parent, delete=False) as out:
            temp = Path(out.name)
            try:
                json.dump(r, out, allow_nan=False)
                out.flush()
                os.fsync(out.fileno())
                temp.replace(self.path)
                self.record = r
            finally:
                temp.unlink(missing_ok=True)
        fd = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def load(self):
        try:
            r = json.loads(self.path.read_text())
            if (
                type(r) is not dict
                or set(r) != {"version", "id", "phase", "expires", "temporary"}
                or type(r["version"]) is not int
                or r["version"] != 1
                or r["phase"] not in ("waiting", "playing", "restoring")
                or type(r["id"]) is not str
                or not re.fullmatch("[0-9a-f]{24}", r["id"])
                or type(r["expires"]) is not int
                or r["expires"] < 0
                or type(r["temporary"]) is not int
                or not 10 < r["temporary"] < 2**31
            ):
                raise ValueError
        except FileNotFoundError:
            self.record = None
            self.blocked = False
        except (OSError, ValueError, TypeError):
            self.blocked = True
            self.warning = READ_ERROR
        else:
            self.record = r
            self.blocked = False

    def cancel(self):
        job, self.task = self.task, None
        if job is not None and job is not asyncio.current_task():
            job.cancel()
        return job

    def clear(self, value):
        self.path.unlink(missing_ok=True)
        self.cancel()
        self.record = None
        self.warning = None if value == keepalive.INSTALLED else MANUAL

    def start_observer(self):
        if self.record and not self.blocked and self.task is None:
            self.task = asyncio.create_task(
                self.observe(self.record["id"]), name="jbl-one-playback-keepalive"
            )

    async def start_locked(self):
        self.load()
        if self.record or self.blocked:
            raise Conflict("Long pause has already been selected. Refresh the remote.")
        current, always = await asyncio.to_thread(keepalive.options)
        if current != keepalive.INSTALLED:
            raise ValueError(
                "Long pause leaves a custom Kodi keepalive unchanged. The regular setting here is 10 minutes."
            )
        self.warning = None
        self.save(
            dict(
                version=1,
                id=secrets.token_hex(12),
                phase="waiting",
                expires=int(self.clock()) + WINDOW,
                temporary=always,
            )
        )
        try:
            await durable_change(current, always)
        except asyncio.CancelledError:
            self.start_observer()
            raise
        except Exception:
            await self.restore_locked()
            if self.record:
                self.start_observer()
            raise
        self.start_observer()
        return self.status()

    async def restore_locked(self):
        if self.blocked or not self.record:
            return not self.blocked
        try:
            current = await asyncio.to_thread(keepalive.read)
            temporary = self.record["temporary"]
            if current != temporary:
                self.clear(current)
                return True
            # Always perform a second current-value and player check inside
            # Kodi's host before a write. Do not close the sink under a movie.
            if self.record["phase"] != "restoring":
                self.save(dict(self.record, phase="restoring"))
            await durable_change(temporary, keepalive.INSTALLED)
            self.clear(keepalive.INSTALLED)
            return True
        except BlockingIOError:
            self.save(dict(self.record, phase="playing"))
            self.warning = None
            return False
        except Exception:
            self.warning = WARNING
            return False

    async def return_locked(self, session_id):
        self.load()
        if self.blocked or not self.record or self.record["id"] != session_id:
            raise Conflict("Long pause changed. Refresh before returning to the ten-minute setting.")
        confirmed = await self.restore_locked()
        if not confirmed:
            self.start_observer()
            raise Conflict(self.warning or "Long pause ends automatically when Kodi stops playing.")
        return self.status()

    async def observe(self, session_id):
        task = asyncio.current_task()
        failures = 0
        try:
            while self.task is task and self.record and self.record["id"] == session_id:
                record = self.record
                phase = record["phase"]
                remaining = max(0, min(WINDOW, record["expires"] - int(self.clock())))
                timeout = remaining if phase == "waiting" else 43200
                if phase == "restoring":
                    reply = {"ended": True}
                else:
                    try:
                        reply = await asyncio.wait_for(self.wait(phase, timeout), timeout + 22)
                    except Exception:
                        reply = {}
                async with self.limit:
                    if self.task is not task or record != self.record:
                        continue
                    if type(reply) is dict and reply.get("playing") is True:
                        if phase != "playing":
                            self.save(dict(record, phase="playing"))
                        failures = 0
                        continue
                    if type(reply) is dict and reply.get("ended") is True:
                        if await self.restore_locked():
                            return
                        if self.record and self.record["phase"] == "playing" and not self.warning:
                            continue
                    failures += 1
                    if failures >= 4:
                        self.warning = WARNING
                        return
                await asyncio.sleep(2**failures)
        except (ValueError, OSError):
            self.warning = WARNING
        finally:
            if self.task is task:
                self.task = None

    async def recover(self):
        async with self.limit:
            self.load()
            if self.blocked or self.record is None:
                return
            try:
                value = await asyncio.to_thread(keepalive.read)
                if value != self.record["temporary"]:
                    self.clear(value)
                    return
            except Exception:
                self.warning = WARNING
            self.start_observer()

    async def close(self):
        observer = self.cancel()
        if observer is not None:
            with suppress(asyncio.CancelledError):
                await observer
