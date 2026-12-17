"""Temporary JBL PureVoice setting for explicitly requested Kodi Voice playback."""

import asyncio
from contextlib import suppress
import json
import os
from pathlib import Path
from shlex import quote
from tempfile import NamedTemporaryFile

import bar
import native
import playback
import ugoos


VOICE_MODES = frozenset(("cinema-plus", "surround-plus", "voice", "clear", "night-cinema"))
_OWNER_ACTIONS = frozenset(("pure", "scene", "original", "undo"))
_UNDO = {"version": "1", "input": "HDMI1", "prior_pure": "1"}
_WAIT_WARNING = "PureVoice restore is pending. Kodi did not confirm that Voice playback ended."
_BAR_WARNING = "PureVoice restore is pending. The bar setting could not be confirmed."
_SOURCE_WARNING = "PureVoice restore is pending. Use HDMI 1, volume 1 to 12, and Personal Listening off."
_FILE_WARNING = "PureVoice restore is pending. The saved setting could not be read or cleared."


async def _read_bar(device):
    pure = await bar.fetch(device, "getPureVoiceState")
    volume = await bar.fetch(device, "getVolumeLevel")
    personal = await bar.fetch(device, "getPersonalListeningMode")
    source = await bar.fetch(device, "getMediaSource")
    return {
        "pure": pure["purevoice_state"],
        "level": int(volume["volume_level"]),
        "personal": personal["status"],
        "input": source["media_source"],
    }


async def wait_voice_end():
    """Make one cancellable, read-only Kodi watcher call through the existing transport."""
    command = "cd " + quote(playback.ROOT) + " && python3 -B engine.py wait-voice"
    process = await asyncio.create_subprocess_exec(
        *ugoos.ssh_args(),
        command,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        stdout, _ = await asyncio.wait_for(process.communicate(), 12 * 3600 + 60)
        if process.returncode != 0:
            return {"ended": False, "retryable": True}
        return json.loads(stdout)
    finally:
        if process.returncode is None:
            with suppress(ProcessLookupError):
                process.kill()
            await process.wait()


async def confirmed_end():
    """Reconnect a lost active-session watcher briefly, then keep the warning and journal."""
    for delay in (0, 1, 3, 6):
        if delay:
            await asyncio.sleep(delay)
        try:
            reply = await wait_voice_end()
        except (OSError, ValueError, asyncio.TimeoutError):
            continue
        if not isinstance(reply, dict) or reply.get("retryable") is not True:
            return reply
    return {"ended": False}


def _safe_hdmi(state):
    return (
        state.get("input") == "HDMI1"
        and type(state.get("level")) is int
        and 1 <= state["level"] <= 12
        and state.get("personal") == "off"
    )


class VoiceSession:
    """Serialize writes using the bridge's LIMIT and its existing bar file lock.

    The bridge calls listen_locked and owner_applied_locked inside both locks.
    Call recover once at startup and close during cleanup, outside those locks.
    Expose warning in controller status so an interrupted restore stays visible.
    """

    def __init__(
        self,
        limit,
        bar_lock,
        get_device,
        undo_path,
        *,
        read_bar=_read_bar,
        switch=native.switch,
        wait=confirmed_end,
    ):
        self._limit = limit
        self._bar_lock = bar_lock
        self._get_device = get_device
        self._path = Path(undo_path)
        self._read_bar = read_bar
        self._switch = switch
        self._wait = wait
        self._watcher = None
        self._revision = 0
        self.warning = None

    def _has_undo(self):
        try:
            saved = json.loads(self._path.read_text())
        except FileNotFoundError:
            return False
        if saved != _UNDO:
            raise ValueError("Invalid PureVoice restore record")
        return True

    def _save_undo(self):
        with NamedTemporaryFile(mode="w", dir=self._path.parent, delete=False) as journal:
            temporary = Path(journal.name)
            try:
                json.dump(_UNDO, journal)
                journal.flush()
                os.fsync(journal.fileno())
                temporary.replace(self._path)
            finally:
                temporary.unlink(missing_ok=True)

    def _cancel_watch(self):
        watcher, self._watcher = self._watcher, None
        if watcher is not None and watcher is not asyncio.current_task():
            watcher.cancel()
        return watcher

    def _clear_undo(self):
        self._path.unlink(missing_ok=True)
        self._cancel_watch()
        self.warning = None

    def _start_watch(self):
        if self._watcher is None:
            self._watcher = asyncio.create_task(self._watch(self._revision), name="jbl-voice-restore")

    async def _verify_before_playback(self, device, level):
        state = await self._read_bar(device)
        if not _safe_hdmi(state) or state["level"] != level or state.get("pure") not in ("0", "1"):
            raise RuntimeError("Bar settings changed before playback. Refresh and try again.")
        return state["pure"]

    async def _suppress_locked(self, level):
        device = await self._get_device()
        if await self._verify_before_playback(device, level) == "0":
            return
        self._save_undo()
        try:
            await self._switch(device, "pure", False)
            if await self._verify_before_playback(device, level) != "0":
                raise RuntimeError("PureVoice off could not be confirmed before playback.")
        except Exception:
            self._cancel_watch()
            await self._restore_locked()
            raise

    async def _restore_locked(self):
        try:
            if not self._has_undo():
                self.warning = None
                return
        except (OSError, ValueError):
            self.warning = _FILE_WARNING
            return

        try:
            device = await self._get_device()
            state = await self._read_bar(device)
            if state.get("input") != "HDMI1":
                self.warning = _SOURCE_WARNING
                return
            if state.get("pure") != "1":
                if state.get("pure") != "0":
                    self.warning = _BAR_WARNING
                    return
                if not _safe_hdmi(state):
                    self.warning = _SOURCE_WARNING
                    return
                await self._switch(device, "pure", True)
        except Exception:
            self.warning = _BAR_WARNING
            return

        try:
            self._clear_undo()
        except OSError:
            self.warning = _FILE_WARNING

    async def _watch(self, revision):
        task = asyncio.current_task()
        retry = False
        try:
            try:
                reply = await self._wait()
            except Exception:
                reply = None
            async with self._limit:
                if self._watcher is not task:
                    return
                if not isinstance(reply, dict) or reply.get("ended") is not True:
                    self.warning = _WAIT_WARNING
                    return
                # A Kodi switch can commit between remote confirmation and SSH delivery.
                if revision != self._revision:
                    retry = True
                    return
                try:
                    with self._bar_lock():
                        await self._restore_locked()
                except BlockingIOError:
                    self.warning = _BAR_WARNING
        finally:
            if self._watcher is task:
                self._watcher = None
                if retry:
                    self._start_watch()

    async def recover(self):
        """Recover an interrupted owner-started session using a fresh Kodi confirmation."""
        async with self._limit:
            try:
                with self._bar_lock():
                    if self._has_undo():
                        self._start_watch()
            except (OSError, ValueError):
                self.warning = _FILE_WARNING

    async def close(self):
        watcher = self._cancel_watch()
        if watcher is not None:
            with suppress(asyncio.CancelledError):
                await watcher

    def owner_applied_locked(self, action):
        """Release ownership after a successful explicit native PureVoice-related action."""
        if action in _OWNER_ACTIONS:
            self._cancel_watch()
            try:
                self._clear_undo()
            except OSError:
                self.warning = _FILE_WARNING

    async def listen_locked(self, mode, state, play, *, jump=0):
        """Wrap the validated bridge playback call while the caller holds both locks."""
        is_voice = mode in VOICE_MODES
        try:
            pending = self._has_undo()
        except (OSError, ValueError):
            self.warning = _FILE_WARNING
            if is_voice and not jump:
                raise RuntimeError(_FILE_WARNING) from None
            pending = False

        self._revision += 1
        try:
            if is_voice and not jump:
                if not _safe_hdmi(state) or state.get("pure") not in ("0", "1"):
                    raise ValueError("Verify HDMI 1, PureVoice, and a safe listening volume first.")
                if state["pure"] == "1":
                    await self._suppress_locked(state["level"])

            operation = asyncio.ensure_future(play())
            try:
                result = await asyncio.shield(operation)
            except asyncio.CancelledError:
                with suppress(Exception):
                    await asyncio.shield(operation)
                raise

            if not is_voice and pending and isinstance(result, dict) and result.get("ok") is True:
                self._cancel_watch()
                await self._restore_locked()
            elif is_voice and not jump and isinstance(result, dict) and result.get("ok") is True:
                self.warning = None
            return result
        finally:
            if self.warning is None:
                try:
                    if self._has_undo():
                        self._start_watch()
                except (OSError, ValueError):
                    self.warning = _FILE_WARNING
