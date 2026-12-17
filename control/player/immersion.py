"""On-demand soundtrack analysis. The playing Kodi stream is never redirected or restarted."""

import hashlib
import json
import os
from pathlib import Path
import re
import select
import socket
import subprocess
import sys
import time

import engine
from immersion_formats import DESCRIPTIONS


TOKEN = re.compile("[a-f0-9]{32}")
METER = engine.HOME / "meter"
BURST = Path("/proc/asound/card0/pcm0p/sub0/hw_params")
HBR = Path("/proc/asound/card0/pcm3p/sub0/hw_params")
SECONDS = 12
ERRORS = (engine.PlaybackError, OSError, KeyError, ValueError, TypeError, IndexError, AttributeError)


def identity(player):
    audio = player["audio"]
    fields = (player["id"], player["uri"], audio["index"], audio["codec"].lower(), audio["channels"])
    return hashlib.sha256(json.dumps(fields, separators=(",", ":")).encode()).hexdigest()[:32]


def carrier(codec, *, reader=None):
    # The HBR carrier's channel count and clock are transport properties.
    # Neither is the number of rendered speakers or the source sample rate.
    if codec in ("eac3", "eac3_ddp_atmos"):
        channels, rate = 2, 192000
    elif codec in ("ac3", "dca", "dts"):
        channels, rate = 2, 48000
    elif codec in DESCRIPTIONS:
        channels, rate = 8, 192000
    else:
        return {}
    # After reconfiguration CoreELEC can assign HBR to either HDMI output
    # node. Require one unambiguous, exact carrier and Kodi passthrough.
    matches = 0
    for path in dict.fromkeys((HBR, BURST)):
        try:
            rows = dict(line.split(": ", 1) for line in path.read_text().splitlines() if ": " in line)
            if (
                rows.get("format") == "S16_LE"
                and int(rows["channels"]) == channels
                and int(rows["rate"].split()[0]) == rate
            ):
                matches += 1
        except (OSError, ValueError, KeyError, IndexError):
            continue
    if matches != 1:
        return {}
    read = reader or engine.rpc
    if (
        read("XBMC.GetInfoBooleans", booleans=["Player.Passthrough"]).get("Player.Passthrough")
        is not True
    ):
        return {}
    return {"channels": channels, "rate": rate}


def status_for(player, *, reader=None):
    try:
        if not player or player["speed"] not in (0, 1) or player["total"] < 3500:
            return {}
        audio = player["audio"]
        codec = audio["codec"].lower()
        if codec not in DESCRIPTIONS or audio["channels"] not in (6, 8, 10, 12):
            return {}
        if type(audio["index"]) is not int or not 0 <= audio["index"] <= 255:
            return {}
        if not os.access(METER, os.X_OK) or not os.access(engine.FFMPEG, os.X_OK):
            return {}
        engine.approved_media(player["uri"])
        info = carrier(codec, reader=reader)
        if info:
            return dict(track_token=identity(player), codec=codec, label=DESCRIPTIONS[codec], carrier=info)
    except ERRORS:
        pass
    return {}


def checked_player(token):
    p = engine.current_player(strict=True)
    if status_for(p).get("track_token") != token:
        raise engine.PlaybackError("Start original Dolby or DTS passthrough on a local multichannel title.")
    return p


class WatchReads:
    """One bounded, loopback-only Kodi connection while the temporary curve is active."""

    def __init__(self):
        self.link = None
        self.sequence = 0
        self.pending = b""

    def close(self):
        if self.link is not None:
            self.link.close()
            self.link = None
        self.pending = b""

    def read(self, method, **params):
        if method not in (
            "Player.GetActivePlayers",
            "Player.GetItem",
            "Player.GetProperties",
            "XBMC.GetInfoBooleans",
        ):
            raise engine.PlaybackError("Only playback readings are supported.")
        if self.link is None:
            self.link = socket.create_connection(("127.0.0.1", 9090), timeout=1.8)
        self.sequence += 1
        message = dict(jsonrpc="2.0", id=self.sequence, method=method, params=params)
        until = time.monotonic() + 1.8
        self.link.settimeout(1.8)
        self.link.sendall(json.dumps(message).encode())
        decoder = json.JSONDecoder()
        received = len(self.pending)
        while received < 262144 and time.monotonic() < until:
            self.link.settimeout(max(0.01, until - time.monotonic()))
            data = self.link.recv(16384)
            if not data:
                break
            received += len(data)
            self.pending += data
            try:
                remaining = self.pending.decode()
            except UnicodeDecodeError:
                continue
            while remaining.strip():
                try:
                    reply, end = decoder.raw_decode(remaining.lstrip())
                except ValueError:
                    break
                remaining = remaining.lstrip()[end:]
                if type(reply) is dict and reply.get("id") == self.sequence:
                    self.pending = remaining.encode()
                    if "result" not in reply:
                        raise engine.PlaybackError("Kodi is changing playback.")
                    return reply["result"]
            self.pending = remaining.encode()
        raise engine.PlaybackError("Kodi did not confirm the current selection.")

    def wait(self):
        # Notifications are only a wakeup. Read the current player again for
        # authoritative state. The timeout catches a missing Kodi notification.
        if self.link is not None and not self.pending:
            select.select([0, self.link], [], [], 5)


def playback_boundary(watch, connected, active, seconds):
    """A finite, user-started HDMI hold. It never receives a file name or opens media."""
    until = time.monotonic() + seconds
    empty = 0
    while connected():
        players = watch.read("Player.GetActivePlayers")
        if type(players) is not list:
            return {"retryable": True}
        if players:
            if not active:
                return {"playing": True}
            empty = 0
        elif active:
            empty += 1
            if empty >= 3:
                return {"ended": True}
        elif time.monotonic() >= until:
            return {"ended": True}
        if active and time.monotonic() >= until:
            return {"playing": True}
        if empty:
            time.sleep(1)
        else:
            watch.wait()
    return {"cancelled": True}


def wait_end(token, *, connected=lambda: True, watch=None):
    """Ignore speed, small seeks, short gaps and missing HDMI state during a pause."""
    deadline = time.monotonic() + engine.MAX_SESSION_SECONDS
    changes = failures = 0
    while time.monotonic() < deadline and connected():
        try:
            player = engine.current_player(strict=True, reader=watch.read if watch else None)
            same = bool(player) and identity(player) == token
            if same and player["speed"] == 1:
                # If the owner changes to decoded PCM, the native EQ no longer belongs to this mode.
                read = watch.read if watch else engine.rpc
                same = (
                    read("XBMC.GetInfoBooleans", booleans=["Player.Passthrough"])["Player.Passthrough"]
                    is True
                )
        except ERRORS:
            if watch:
                watch.close()
            changes = 0
            failures += 1
            if failures >= 6:
                return {"ended": False, "retryable": True}
        else:
            failures = 0
            changes = 0 if same else changes + 1
            if changes >= 3:
                return {"ended": True}
            if same and watch:
                watch.wait()
                continue
        time.sleep(0.75)
    return {"ended": False}


def decode(path, track, start_ms, channels, step, voice, rear):
    args = [
        "nice",
        "-n",
        "8",
        *engine.ffmpeg_base(),
        "-v",
        "error",
        "-filter_threads",
        "1",
        "-threads",
        "2",
        *engine.seek_input(path, start_ms),
        *engine.input_options(path),
        "-map",
        f"0:a:{track}",
        "-vn",
        "-sn",
        "-dn",
        "-t",
        str(SECONDS),
        "-af",
        "aresample=48000",
        "-ar",
        "48000",
        "-c:a",
        "pcm_f32le",
        "-f",
        "f32le",
        "pipe:1",
    ]
    measure = ["nice", "-n", "8", str(METER), str(channels), str(step), str(voice), str(rear)]
    # Deliver decoded channels to an anonymous pipe. Never write an intermediate file
    # or attach this job to an audio device. Both children are reaped on timeout.
    with subprocess.Popen(
        args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
    ) as source:
        try:
            done = subprocess.run(
                measure, stdin=source.stdout, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=28
            )
            source.stdout.close()
            if done.returncode or source.wait(timeout=3):
                raise engine.PlaybackError("The soundtrack could not be measured. Keep Original audio.")
        finally:
            source.stdout.close()
            if source.poll() is None:
                source.kill()
    return json.loads(done.stdout)


def measure(token, step, voice, rear):
    if type(step) is not int or not 1 <= step <= 12 or voice not in (0, 1) or rear not in (0, 1):
        raise engine.PlaybackError("Check the listening level.")
    p = checked_player(token)
    path = engine.approved_media(p["uri"], for_decode=True)
    start = max(0, min(p["position"] - 6000, p["total"] - 1000 * SECONDS))
    codec = p["audio"]["codec"].lower()
    track = p["audio"]["index"]
    # Inspect only the selected original track. Do not touch subtitles or a video output.
    layout, _ = engine.inspect(
        path, track, None, start, p["audio"]["channels"], expected_codec=codec, audio_only=True
    )
    channels = engine.input_channels(layout)
    if channels not in (6, 8, 10, 12):
        raise engine.PlaybackError("This soundtrack has an unsupported layout.")
    checked_player(token)
    data = decode(path, track, start, channels, step, voice, rear)
    if data["channels"] != channels or not 48000 <= data["frames"] <= (SECONDS + 1) * 48000:
        raise engine.PlaybackError("Choose a longer passage with audible sound.")
    checked_player(token)
    return dict(ok=True, codec=codec, label=DESCRIPTIONS[codec], layout=layout, reading=data)


def cli(args):
    if len(args) == 3 and args[0] == "hold" and args[1] in ("waiting", "playing") and args[2].isdigit():
        seconds = int(args[2])
        if not 0 <= seconds <= engine.MAX_SESSION_SECONDS:
            raise engine.PlaybackError("Unsupported hold duration.")
        poller = select.poll()
        poller.register(0, select.POLLIN | select.POLLERR | select.POLLHUP)
        watch = WatchReads()
        try:
            return playback_boundary(watch, lambda: not poller.poll(0), args[1] == "playing", seconds)
        except ERRORS:
            return {"retryable": True}
        finally:
            watch.close()
    if len(args) < 2 or not TOKEN.fullmatch(args[1]):
        raise engine.PlaybackError("Refresh the selected soundtrack.")
    command, token = args[:2]
    if command == "check" and len(args) == 2:
        checked_player(token)
        return {"ok": True}
    if command == "wait" and len(args) == 2:
        # A closed SSH stdin terminates the read-only watcher on a manual return.
        poller = select.poll()
        poller.register(0, select.POLLIN | select.POLLERR | select.POLLHUP)
        watch = WatchReads()
        try:
            return wait_end(token, connected=lambda: not poller.poll(0), watch=watch)
        finally:
            watch.close()
    if command == "measure" and len(args) == 5 and all(re.fullmatch(r"[0-9]{1,2}", n) for n in args[2:]):
        return measure(token, *map(int, args[2:]))
    raise engine.PlaybackError("Unsupported Immersive Match action.")


if __name__ == "__main__":
    try:
        result = cli(sys.argv[1:])
        print(json.dumps(result, allow_nan=False))
    except engine.PlaybackError as err:
        print(json.dumps({"error": str(err)}))
    except Exception:
        print(
            json.dumps({"error": "Local soundtrack analysis was interrupted. Original playback was kept."})
        )
