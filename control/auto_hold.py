"""Reconcile Auto's HDMI keepalive from the controller's confirmed idle path."""

import json
import os
from pathlib import Path
from subprocess import SubprocessError
from tempfile import NamedTemporaryFile

import keepalive

_OFF = "HDMI hold off."
_ACTIVE = "HDMI hold active."
_KEPT = "Your Kodi HDMI keepalive setting was kept."
_PENDING = "HDMI hold is unconfirmed. With Auto off, choose Restore 10 minutes or Keep Kodi setting."
_BUSY_ENABLE = "HDMI hold waits for Kodi to stop."
_BUSY_RESTORE = "HDMI hold will restore after Kodi stops."
_BUSY_RESOLUTION = "Kodi is playing. Stop playback, then retry Restore 10 minutes."
_UNAVAILABLE = "Kodi HDMI keepalive could not be verified."
_FILE_ERROR = (
    "HDMI hold receipt is unavailable. With Auto off, choose Keep Kodi setting."
)
_PHASES = ("preparing", "owned", "restoring", "external")
_FIELDS = {"version", "phase", "prior", "temporary"}
_KODI_ERRORS = (
    OSError,
    SubprocessError,
    RuntimeError,
    ValueError,
    KeyError,
    TypeError,
    IndexError,
    AttributeError,
)


class AutoHold:
    """Manage only the verified 10 Minutes to Always transition.

    Pass the dedicated Auto receipt path. The controller serializes reconcile
    calls with its lock and waits for manual Long Pause to finish. Reconcile
    returns the same short text as status. pending also covers uncertain
    ownership, which blocks a conflicting manual Long Pause change.
    When needs_resolution is true, present Restore 10 minutes and Keep Kodi
    setting as explicit owner actions after Auto is off.
    """

    def __init__(self, path):
        self.path = Path(path)
        self._receipt = None
        self._blocked = False
        self._status = _OFF
        if self._load() and self._receipt:
            self._status = _KEPT if self._receipt["phase"] == "external" else _PENDING

    def status(self):
        return self._status

    @property
    def pending(self):
        return self._blocked or (
            self._receipt is not None and self._receipt["phase"] != "external"
        )

    @property
    def needs_resolution(self):
        return self._blocked or (
            self._receipt is not None
            and self._receipt["phase"] in ("preparing", "restoring")
        )

    def _load(self):
        try:
            with self.path.open() as file:
                receipt = json.load(file)
            if (
                type(receipt) is not dict
                or set(receipt) != _FIELDS
                or type(receipt["version"]) is not int
                or receipt["version"] != 1
                or receipt["phase"] not in _PHASES
                or type(receipt["prior"]) is not int
                or receipt["prior"] != keepalive.INSTALLED
                or type(receipt["temporary"]) is not int
                or not keepalive.INSTALLED < receipt["temporary"] < 2**31
            ):
                raise ValueError("Invalid Auto HDMI hold receipt.")
        except FileNotFoundError:
            receipt = None
        except (OSError, ValueError, TypeError):
            self._blocked = True
            self._status = _FILE_ERROR
            return False
        self._receipt = receipt
        self._blocked = False
        return True

    def _sync_directory(self):
        directory = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)

    def _save(self, receipt, phase):
        record = {**receipt, "phase": phase}
        with NamedTemporaryFile(mode="w", dir=self.path.parent, delete=False) as file:
            temporary = Path(file.name)
            try:
                json.dump(record, file, allow_nan=False)
                file.flush()
                os.fsync(file.fileno())
                temporary.replace(self.path)
                self._receipt = record
                self._sync_directory()
            finally:
                temporary.unlink(missing_ok=True)

    def _clear(self):
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass
        else:
            self._sync_directory()
        self._receipt = None

    def _begin(self, current, always):
        receipt = {"version": 1, "prior": keepalive.INSTALLED, "temporary": always}
        if current != receipt["prior"]:
            self._save(receipt, "external")
            return _KEPT
        self._save(receipt, "preparing")
        try:
            keepalive.idle_change(current, always)
        except BlockingIOError:
            # The idle guard reported that no write has occurred.
            self._clear()
            return _BUSY_ENABLE
        except _KODI_ERRORS:
            return _PENDING
        self._save(receipt, "owned")
        return _ACTIVE

    def _restore(self, receipt):
        temporary, prior = receipt["temporary"], receipt["prior"]
        phase = receipt["phase"]
        self._save(receipt, "restoring")
        try:
            keepalive.idle_change(temporary, prior)
        except BlockingIOError:
            self._save(receipt, phase)
            return _BUSY_RESTORE if phase == "owned" else _BUSY_RESOLUTION
        except _KODI_ERRORS:
            return _PENDING
        self._clear()
        return _OFF

    def _reconcile(self, enabled):
        receipt = self._receipt
        if receipt is None and not enabled:
            return _OFF
        if receipt and receipt["phase"] == "external":
            if not enabled:
                self._clear()
            return _KEPT
        uncertain = self.needs_resolution
        try:
            current, always = keepalive.options()
        except _KODI_ERRORS:
            return _PENDING if uncertain else _UNAVAILABLE
        if receipt is None:
            return self._begin(current, always)
        if current != receipt["temporary"] or always != receipt["temporary"]:
            if enabled:
                self._save(receipt, "external")
            else:
                self._clear()
            return (
                _OFF
                if uncertain and not enabled and current == receipt["prior"]
                else _KEPT
            )
        if uncertain:
            return _PENDING
        return _ACTIVE if enabled else self._restore(receipt)

    def reconcile(self, enabled):
        """Reconcile the owner's current Auto choice under the controller lock."""
        if type(enabled) is not bool:
            raise ValueError("The Auto setting must be on or off.")
        if self._load():
            try:
                self._status = self._reconcile(enabled)
            except OSError:
                self._blocked = True
                self._status = _FILE_ERROR
        return self._status

    def resolve(self, choice, *, enabled=False):
        """Honor an explicit Restore 10 minutes or Keep Kodi setting action."""
        if type(choice) is not str or choice not in ("restore", "keep"):
            raise ValueError("Choose Restore 10 minutes or Keep Kodi setting.")
        if enabled is not False:
            raise ValueError("Turn Auto off before resolving HDMI hold.")
        readable = self._load()
        if not self.needs_resolution:
            if self._receipt is None:
                self._status = _OFF
            return self._status
        try:
            if choice == "keep":
                self._clear()
                self._blocked = False
                self._status = _KEPT
            elif readable:
                self._status = self._resolve_restore(self._receipt)
        except OSError:
            self._blocked = True
            self._status = _FILE_ERROR
        return self._status

    def _resolve_restore(self, receipt):
        try:
            current, always = keepalive.options()
        except _KODI_ERRORS:
            return _PENDING
        if current != receipt["temporary"] or always != receipt["temporary"]:
            self._clear()
            return _OFF if current == receipt["prior"] else _KEPT
        return self._restore(receipt)
