"""Only controls the active video via the paired Ugoos. No external source input."""

import json
import os
import re
import shlex
import ugoos

ROOT = os.environ.get(
    "JBL_PLAYER_ROOT",
    "/storage/.kodi/userdata/addon_data/script.jbl1300x.companion/player",
)
MODES = (
    "night-cinema",
    "bass-focus",
    "rear-clarity",
    "clear",
    "details",
    "voice",
    "wide",
    "cinema-plus",
    "surround-plus",
    "room-mono",
    "room-stereo",
    "original",
)


def _env_prefix():
    names = ("JBL_HOST", "JBL_NFS_HOST", "JBL_MEDIA_ROOTS", "JBL_CAST_HOST", "JBL_KODI_TEMP")
    return "".join(
        "export %s=%s; " % (name, shlex.quote(os.environ[name]))
        for name in names
        if os.environ.get(name)
    )


def cmd(args, timeout):
    data = ugoos.run(_env_prefix() + "cd " + ROOT + " && python3 -B engine.py " + args, timeout=timeout)
    return json.loads(data)


def status():
    return cmd("status", 5)


def valid_resume(value, mode, jump):
    return value is None or (
        not jump
        and mode != "original"
        and isinstance(value, str)
        and re.fullmatch("[0-9a-f]{24}", value) is not None
    )


def switch(mode, volume=6, jump=0, resume=None, *, expected=None):
    if type(jump) != int or jump not in (-600, -120, -30, 0, 30, 120, 600):
        raise ValueError("Unsupported skip")
    if mode not in MODES or type(volume) != int or volume not in range(1, 33):
        raise ValueError("Unsupported mode or level")
    if not valid_resume(resume, mode, jump):
        raise ValueError("Invalid stopping point")
    suffix = f" {resume}" if resume is not None else ""
    # Allow the engine to finish startup and a possible track restoration.
    if expected is not None:
        if (
            type(expected) is not str
            or not re.fullmatch("[a-f0-9]{32}", expected)
            or jump
            or resume is not None
            or mode not in ("surround-plus", "cinema-plus", "clear")
        ):
            raise ValueError("Invalid automatic playback selection")
        result = cmd(f"auto {mode} {volume} {expected}", 75)
    else:
        result = cmd(f"switch {mode} {volume} {jump}{suffix}", 75)
    if result.get("error"):
        raise ValueError(result["error"])
    return result
