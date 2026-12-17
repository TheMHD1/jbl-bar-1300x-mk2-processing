#!/usr/bin/env python3
"""Replace the current Kodi video's audio with a temporary local listening mix."""

import contextlib
import fcntl
import hashlib
import http.server
import json
import os
from pathlib import Path
import re
import secrets
import select
import signal
import socket
import subprocess
import sys
import threading
import time
from volume import Follow
import indexed
from urllib.parse import unquote, urlsplit

HOME = Path(__file__).resolve().parent
FFMPEG = HOME / "remix"
MIXER = HOME / "mix"
NFS_HOST = os.environ.get("JBL_NFS_HOST", "")
RUNTIME = Path(os.environ.get("JBL_PLAYER_RUNTIME", "/tmp/jbl-player"))
MOUNTS = RUNTIME / "media"
LOCAL_ROOTS = tuple(
    Path(p) for p in os.environ.get("JBL_MEDIA_ROOTS", "/storage/videos").split(os.pathsep) if p
)
FORMATS = {
    ".mkv": "matroska",
    ".avi": "avi",
    ".mp4": "mov",
    ".m4v": "mov",
    ".mov": "mov",
    ".ts": "mpegts",
    ".m2ts": "mpegts",
}
MODES = {
    "night-cinema": "Night Cinema",
    "rear-clarity": "Rear Clarity",
    "bass-focus": "Bass Focus",
    "wide": "Flex Wide",
    "cinema-plus": "Cinema Plus",
    "surround-plus": "Surround Plus",
    "clear": "PureVoice 2.0 + SmartDetails",
    "details": "SmartDetails",
    "voice": "MK2 PureVoice 2.0",
    "room-mono": "Room mono",
    "room-stereo": "Room stereo",
    "original": "Original audio",
}
SUPPORTED_AUDIO = {
    "truehd_atmos",
    "eac3_ddp_atmos",
    "dtshd_ma_x",
    "dtshd_ma_x_imax",
    "dtshd_ma",
    "dtshd_hra",
    "dtsma",
    "dtshd",
    "aac",
    "aac_latm",
    "ac3",
    "eac3",
    "dca",
    "dts",
    "truehd",
    "mlp",
    "flac",
    "opus",
    "vorbis",
    "mp3",
    "mp2",
    "alac",
}
LAYOUTS = {
    1: ("mono",),
    2: ("stereo",),
    6: ("5.1", "5.1(side)"),
    8: ("7.1", "7.1.4", "7.1.2"),
    12: ("7.1.4",),
    10: ("7.1.2",),
}
OUTPUT_LAYOUT = "5.1(side)"
STARTUP_BYTES = 96 * 1024
MAX_SESSION_SECONDS = 12 * 3600
ERROR_FD = subprocess.DEVNULL
STREAM_PATTERN = re.compile(r"http://127\.0\.0\.1:([0-9]{1,5})/([a-f0-9]{32})\.mkv\Z")
AUDIO_HEADER = re.compile(r"^\s*Stream #0:\d+.*?: Audio: (\w+).*?,\s*(\d+) Hz,\s*([^,]+)", re.M)


class PlaybackError(Exception):
    """A message safe to send to the owner without media or connection details."""


class WorkerStopped(Exception):
    pass


def stop_worker(signum, frame):
    raise WorkerStopped


def rpc(method, **parameters):
    payload = json.dumps(dict(jsonrpc="2.0", id=1, method=method, params=parameters)).encode()
    until = time.monotonic() + 1.8
    decoder = json.JSONDecoder()
    try:
        with socket.create_connection(("127.0.0.1", 9090), timeout=1.8) as link:
            link.sendall(payload)
            pending = b""
            while len(pending) < 262144:
                link.settimeout(max(0.01, until - time.monotonic()))
                part = link.recv(16384)
                if not part or time.monotonic() >= until:
                    break
                pending += part
                try:
                    remaining = pending.decode()
                except UnicodeDecodeError:
                    continue
                while remaining.strip():
                    try:
                        reply, end = decoder.raw_decode(remaining.lstrip())
                    except ValueError:
                        break
                    if isinstance(reply, dict) and reply.get("id") == 1:
                        if "result" in reply:
                            return reply["result"]
                        raise PlaybackError(f"Kodi rejected {method} during playback.")
                    remaining = remaining.lstrip()[end:]
                pending = remaining.encode()
    except OSError:
        pass
    raise PlaybackError("Kodi's local playback interface is unavailable.")


def milliseconds(clock):
    return (
        clock.get("hours", 0) * 3600000
        + clock.get("minutes", 0) * 60000
        + clock.get("seconds", 0) * 1000
        + clock.get("milliseconds", 0)
    )


def clock_at(ms):
    hours, rest = divmod(max(0, int(ms)), 3600000)
    minutes, rest = divmod(rest, 60000)
    seconds, fraction = divmod(rest, 1000)
    return dict(hours=hours, minutes=minutes, seconds=seconds, milliseconds=fraction)


def current_player(*, strict=False, reader=None):
    read = rpc if reader is None else reader
    videos = [p for p in read("Player.GetActivePlayers") if p.get("type") == "video"]
    if len(videos) != 1:
        if strict and videos:
            raise PlaybackError("Kodi reports more than one video.")
        return None
    player_id = videos[0]["playerid"]
    selection = read("Player.GetItem", playerid=player_id, properties=["file"])["item"]
    properties = read(
        "Player.GetProperties",
        playerid=player_id,
        properties=[
            "time",
            "totaltime",
            "speed",
            "currentaudiostream",
            "currentvideostream",
            "currentsubtitle",
            "subtitleenabled",
            "subtitles",
        ],
    )
    return dict(
        id=player_id,
        uri=selection.get("file", ""),
        content=selection.get("type") if selection.get("type") in ("episode", "movie") else "video",
        position=milliseconds(properties["time"]),
        total=milliseconds(properties["totaltime"]),
        speed=properties["speed"],
        audio=properties.get("currentaudiostream", {}),
        video=properties.get("currentvideostream", {}),
        subtitle_count=len(properties.get("subtitles") or []),
        subtitle=properties.get("currentsubtitle", {}),
        subtitles=properties.get("subtitleenabled", False),
        seen=time.monotonic(),
    )


def runtime():
    RUNTIME.mkdir(mode=0o700, exist_ok=True)
    attributes = RUNTIME.lstat()
    if (
        not RUNTIME.is_dir()
        or RUNTIME.is_symlink()
        or attributes.st_uid != os.getuid()
        or attributes.st_mode & 0o077
    ):
        raise PlaybackError("The private playback runtime directory is unavailable.")


def session_path(token):
    return RUNTIME / f"{token}.json"


def session_for(uri):
    match = STREAM_PATTERN.fullmatch(uri)
    if not match:
        return None
    marker = session_path(match[2])
    try:
        data = json.loads(marker.read_text())
        if data["url"] == uri and time.monotonic() < data["expires"]:
            return data
    except (OSError, ValueError, KeyError):
        pass
    return None


def write_session(meta):
    marker = session_path(meta["token"])
    temporary = marker.with_suffix(".tmp")
    temporary.write_text(json.dumps(meta))
    temporary.replace(marker)


def title_hash(uri):
    return hashlib.sha256(uri.encode("utf-8")).hexdigest()


def previous_stop(uri, duration):
    """Only a matching, currently playing source can offer a continuation."""
    try:
        data = json.loads((RUNTIME / "last-stop.json").read_text())
        if (
            data["title"] == title_hash(uri)
            and type(data["duration"]) is int
            and abs(duration - data["duration"]) <= 1500
            and type(data["position"]) is int
            and 30000 <= data["position"] <= duration - 20000
            and data["mode"] in MODES
            and data["mode"] != "original"
            and re.fullmatch("[0-9a-f]{24}", data["id"])
        ):
            return dict(resume_ms=data["position"], resume_mode=data["mode"], resume_id=data["id"])
    except (OSError, ValueError, TypeError, KeyError):
        pass
    return {}


def forget_stop(uri, duration):
    with contextlib.suppress(OSError):
        if previous_stop(uri, duration):
            (RUNTIME / "last-stop.json").unlink(missing_ok=True)


def save_stop(meta, elapsed):
    """One volatile bookmark, never a write to the original Kodi library."""
    with contextlib.suppress(OSError):
        with (RUNTIME / "switch.lock").open("a") as lock:
            # Player.Open during a mode change can briefly report no players.
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            position = meta["anchor"] + elapsed
            if not 30000 <= position <= meta["duration"] - 20000:
                forget_stop(meta["source"], meta["duration"])
                return
            marker = RUNTIME / "last-stop.json"
            tmp = marker.with_suffix(".tmp")
            tmp.write_text(
                json.dumps(
                    dict(
                        title=title_hash(meta["source"]),
                        id=secrets.token_hex(12),
                        duration=meta["duration"],
                        position=position,
                        mode=meta["mode"],
                    )
                )
            )
            tmp.replace(marker)


def resume_position(resume, old, uri, duration, mode):
    point = previous_stop(uri, duration)
    if old or not point or point["resume_id"] != resume or point["resume_mode"] != mode:
        raise PlaybackError("That stopping point is no longer available. Refresh playback.")
    return point["resume_ms"]


def local_under(root, path):
    try:
        resolved = path.resolve(strict=True)
        if resolved.relative_to(root) == Path(".") or not resolved.is_file():
            raise ValueError
    except (OSError, ValueError):
        raise PlaybackError("The selected media is unavailable on its approved local path.") from None
    return resolved


def mounted_export(export):
    mountpoint = MOUNTS / export
    if mountpoint.resolve() != mountpoint:
        raise PlaybackError("The configured NFS mount path is unavailable.")
    for entry in Path("/proc/self/mountinfo").read_text().splitlines():
        before, _, after = entry.partition(" - ")
        parts, fs = before.split(), after.split()
        if len(parts) < 6 or len(fs) < 3 or parts[4] != str(mountpoint):
            continue
        if fs[0] in ("nfs", "nfs4") and fs[1] == f"{NFS_HOST}:/{export}" and "ro" in parts[5].split(","):
            return True
        raise PlaybackError("The configured path has a different mount.")
    return False


def approved_media(uri, for_decode=False):
    if not isinstance(uri, str) or len(uri) > 4096 or any(ord(c) < 32 for c in uri):
        raise PlaybackError("This playback source cannot be enhanced.")
    if uri.startswith("/"):
        path = Path(uri)
        for root in LOCAL_ROOTS:
            if root in path.parents and ".." not in path.parts and path.suffix.lower() in FORMATS:
                return local_under(root, path)
        raise PlaybackError("Choose a video from an approved local folder or library.")

    parsed = urlsplit(uri)
    if parsed.scheme != "nfs" or parsed.netloc != NFS_HOST or parsed.query or parsed.fragment:
        raise PlaybackError("Choose a video from an approved local folder or library.")
    components = [unquote(part, errors="strict") for part in parsed.path[1:].split("/")]
    if (
        len(components) < 2
        or components[0] not in ("movies", "shows")
        or any(
            part in ("", ".", "..") or any(ord(c) < 32 or c in "/\\" for c in part) for part in components
        )
    ):
        raise PlaybackError("The selected NFS path is unsupported.")
    export, *names = components
    root = MOUNTS / export
    path = root.joinpath(*names)
    if path.suffix.lower() not in FORMATS:
        raise PlaybackError("This video container is unsupported.")
    if not for_decode:
        return path
    runtime()
    if not mounted_export(export):
        root.mkdir(parents=True, exist_ok=True)
        result = subprocess.run(
            [
                "mount",
                "-t",
                "nfs",
                "-o",
                "ro,noexec,nosuid,nodev,nolock,soft,timeo=8,retrans=2",
                f"{NFS_HOST}:/{export}",
                str(root),
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=6,
        )
        if result.returncode or not mounted_export(export):
            raise PlaybackError("The configured read-only NFS export could not be mounted.")
    return local_under(root, path)


def compatible_player(player):
    if not player:
        raise PlaybackError("No compatible local video is playing.")
    if player["speed"] not in (0, 1):
        raise PlaybackError("Return Kodi to normal playback speed first.")
    session = session_for(player["uri"])
    if session:
        return session
    approved_media(player["uri"])
    if player["subtitles"] and player.get("subtitle") and not player["uri"].lower().endswith(".mkv"):
        raise PlaybackError("Active subtitles require an MKV title or Original audio.")
    audio = player["audio"] or {}
    video = player["video"] or {}
    codec = audio.get("codec", "").lower()
    if (
        type(audio.get("index")) is not int
        or audio["index"] < 0
        or audio.get("channels") not in LAYOUTS
        or not (codec in SUPPORTED_AUDIO or codec.startswith("pcm_"))
    ):
        raise PlaybackError("Kodi did not report a compatible selected audio track.")
    if (
        not video.get("codec")
        or type(video.get("index")) is not int
        or video["index"] < 0
        or player["total"] <= 0
    ):
        raise PlaybackError("Kodi did not report a seekable video track.")
    return None


def ffmpeg_base():
    return [str(FFMPEG), "-hide_banner", "-nostdin"]


def input_options(path):
    name = FORMATS[path.suffix.lower()]
    options = ["-protocol_whitelist", "file", "-format_whitelist", name]
    if name == "mov":
        options += ["-enable_drefs", "0"]
    if name == "avi":
        # Xvid B-frames can have decode timestamps only. Use the same inferred
        # presentation timeline when inspecting the seek and when remuxing.
        options += ["-fflags", "+genpts"]
    return options + ["-i", str(path)]


def seek_input(path, position):
    # Some AVI indexes treat -ss 0 as "next keyframe", losing a whole GOP.
    # Start naturally for the first quarter second on those files.
    if path.suffix.lower() == ".avi" and position < 250:
        return []
    return ["-ss", f"{position / 1000:.3f}"]


def mp4_is_protected(path):
    """Read only ISO BMFF box headers and protected track sample descriptions."""
    children = {b"moov", b"trak", b"mdia", b"minf", b"stbl", b"stsd"}
    protected = {b"pssh", b"enca", b"encv", b"enct", b"encs", b"drms", b"drmi"}
    with path.open("rb") as media:

        def walk(first, last, depth=0):
            while first + 8 <= last:
                media.seek(first)
                header = media.read(8)
                if len(header) < 8:
                    break
                size, kind = int.from_bytes(header[:4], "big"), header[4:]
                start = first + 8
                if size == 1:
                    size = int.from_bytes(media.read(8), "big")
                    start += 8
                end = first + size if size else last
                if end < start or end > last:
                    break
                if kind in protected:
                    return True
                if kind in children and depth < 6:
                    payload = start + (8 if kind == b"stsd" else 0)
                    if walk(payload, end, depth + 1):
                        return True
                first = end
            return False

        return walk(0, path.stat().st_size)


def codec_family(codec):
    if codec in ("dtshd_ma", "dtshd_hra", "dtsma", "dtshd", "dca", "dts", "dtshd_ma_x", "dtshd_ma_x_imax"):
        return "dts"
    if codec == "truehd_atmos":
        return "truehd"
    if codec == "eac3_ddp_atmos":
        return "eac3"
    if codec in ("aac", "aac_latm"):
        return "aac"
    return codec


def inspect(
    path,
    audio_index,
    video_index,
    position,
    channels,
    subtitle_index=None,
    subtitle_count=0,
    expected_codec=None,
    *,
    probe_timeout=None,
    audio_only=False,
):
    if FORMATS[path.suffix.lower()] == "mov" and mp4_is_protected(path):
        raise PlaybackError("Protected video or audio cannot be enhanced.")
    if type(audio_index) is not int or audio_index < 0 or channels not in LAYOUTS:
        raise PlaybackError("The audio selection is unsupported.")
    if audio_only:
        # A measurement never reopens the video. Probe one selected packet without
        # a second movie seek or any restrictions on alternate video layers.
        if subtitle_index is not None or video_index is not None:
            raise PlaybackError("An audio measurement cannot select picture or captions.")
        args = (
            ffmpeg_base()
            + ["-v", "info"]
            + input_options(path)
            + ["-map", f"0:a:{audio_index}", "-c:a", "copy", "-frames:a", "1", "-f", "null", "-"]
        )
    else:
        # The framecrc output reports the first copied video packet's relative PTS and time base.
        args = (
            ffmpeg_base()
            + ["-v", "info", *seek_input(path, position)]
            + input_options(path)
            + [
                "-map",
                f"0:v:{video_index}",
                "-c:v",
                "copy",
                "-frames:v",
                "1",
                "-f",
                "framecrc",
                "pipe:1",
            ]
        )
    data = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, timeout=probe_timeout or 10)
    header = data.stderr.decode(errors="replace").split("Output #", 1)[0]
    if re.search(
        r"Unsupported encoding type|Multiple combined encodings not supported|Failed to decode codec private data",
        header,
        re.I,
    ):
        raise PlaybackError("This track encoding is unsupported. Keep Original audio.")
    if re.search(r"\benc_key_id\s*:|\b(?:encrypted|encryption) (?:track|info|scheme)\b", header, re.I):
        raise PlaybackError("Protected video or audio cannot be enhanced.")
    videos = re.findall(r"^\s*Stream #0:\d+.*?: Video: (\w+)", header, re.M)
    if not audio_only and len([c for c in videos if c not in ("mjpeg", "png", "webp", "bmp")]) > 1:
        raise PlaybackError(
            "This title has multiple video layers. Keep Original audio to preserve the complete picture."
        )
    if subtitle_index is not None:
        subtitle_codecs = re.findall(r"^\s*Stream #0:\d+.*?: Subtitle: (\w+)", header, re.M)
        if (
            len(subtitle_codecs) != subtitle_count
            or type(subtitle_index) != int
            or not 0 <= subtitle_index < len(subtitle_codecs)
        ):
            raise PlaybackError(
                "Could not match the active subtitle. Keep Original audio or turn subtitles off."
            )
        if subtitle_codecs[subtitle_index] in ("ass", "ssa") and "Attachment:" in header:
            raise PlaybackError(
                "This subtitle needs its embedded fonts. Keep Original audio or turn captions off."
            )
        if subtitle_codecs[subtitle_index] not in (
            "subrip",
            "hdmv_pgs_subtitle",
            "dvd_subtitle",
            "webvtt",
            "ass",
            "ssa",
        ):
            raise PlaybackError("This subtitle format needs Original audio.")
    tracks = AUDIO_HEADER.findall(header)
    if data.returncode or audio_index >= len(tracks):
        raise PlaybackError("FFmpeg could not read the selected video and audio tracks.")
    codec, _, layout = tracks[audio_index]
    if expected_codec and codec_family(codec) != codec_family(expected_codec.lower()):
        raise PlaybackError(
            "The selected Kodi track and file disagree. Return to the original track and try again."
        )
    if not (codec in SUPPORTED_AUDIO or codec.startswith("pcm_")):
        raise PlaybackError("The selected audio codec is unsupported.")
    layout = layout.strip()
    if layout not in LAYOUTS[channels]:
        raise PlaybackError("The selected audio track has an unsupported channel layout.")
    if audio_only:
        return layout, None
    stream = data.stdout.decode(errors="replace")
    timebase = re.search(r"^#tb 0: (\d+)/(\d+)", stream, re.M)
    frame = re.search(r"^0,\s*[^,]+,\s*(-?\d+),", stream, re.M)
    if not timebase or not frame or int(frame[1]) == -(1 << 63):
        if probe_timeout is not None:
            raise indexed.MissingKeyframe("No keyframe for this cue offset")
        raise PlaybackError("The video has no readable keyframe at this position.")
    anchor = (
        max(0, round(position + 1000 * int(frame[1]) * int(timebase[1]) / int(timebase[2])))
        if seek_input(path, position)
        else 0
    )
    return layout, anchor


def audio_filter(layout, mode="clear"):
    # Stereo stays two-channel until the native, stateful center estimator.
    # Decoded height feeds stay distinct through the MK2 analysis and stereo renderer.
    convert = {
        "mono": "FL=0*FC|FR=0*FC|FC=FC|LFE=0*FC|SL=0*FC|SR=0*FC",
        "5.1": "FL=FL|FR=FR|FC=FC|LFE=LFE|SL=BL|SR=BR",
    }
    prefix = f"pan={OUTPUT_LAYOUT}|{convert[layout]}," if layout in convert else ""
    return prefix + "aresample=48000:async=1:first_pts=0"


def input_channels(layout):
    return {"mono": 6, "stereo": 2, "5.1": 6, "5.1(side)": 6, "7.1": 8, "7.1.2": 10, "7.1.4": 12}[layout]


def lossless_71(meta):
    return meta["layout"].startswith("7.1") and not meta["mode"].startswith("room-")


def remix_command(meta, in_channels, out_channels):
    """Use one demuxer for all tracks, including long gaps between subtitles."""
    path = Path(meta["path"])
    requested = meta.get("requested", meta["anchor"])
    seek = seek_input(path, requested)
    # Copy video from the preceding keyframe, keep that same preroll for audio,
    # and make the keyframe time zero in the temporary Matroska stream.
    args = ffmpeg_base() + [
        "-v",
        "error",
        "-filter_threads",
        "1",
        "-noaccurate_seek",
        *seek,
        "-itsoffset",
        f"{(requested - meta['anchor']) / 1000:.3f}" if seek else "0",
        *input_options(path),
        "-map",
        f"0:v:{meta['video_index']}",
        "-map",
        f"0:a:{meta['track']}",
    ]
    if meta.get("subtitles") and meta.get("subtitle_index") is not None:
        args += [
            "-map",
            f"0:s:{meta['subtitle_index']}",
            "-c:s",
            "copy",
            "-disposition:s:0",
            "+default",
            "-map_metadata:s:s:0",
            f"0:s:s:{meta['subtitle_index']}",
            "-metadata:s:s:0",
            "DURATION=",
            "-max_interleave_delta",
            "350000",
        ]
    filters = [
        audio_filter(meta["layout"], meta["mode"]),
        f"barpcm=input={in_channels}:output={out_channels}",
    ]
    if out_channels == 6:
        # FLAC specifies the rear pair of its six-channel layout as back left/right.
        filters.append("pan=5.1|FL=FL|FR=FR|FC=FC|LFE=LFE|BL=SL|BR=SR")
    if meta.get("duration"):
        duration = max(0.001, (meta["duration"] - meta["anchor"]) / 1000)
        args += ["-metadata", f"DURATION={duration:.3f}"]
    if meta.get("indexed_mux"):
        args += ["-cluster_size_limit", "0", "-write_crc32", "0", "-timestamp_scale", "1000000"]
    return args + [
        "-af",
        ",".join(filters),
        "-map_metadata:g",
        "-1:g",
        "-map_metadata:s:a:0",
        f"0:s:a:{meta['track']}",
        "-metadata:s:a:0",
        "DURATION=",
        "-metadata:s:a:0",
        f"title={MODES[meta['mode']]}",
        "-disposition:a:0",
        "default",
        "-map_chapters",
        "0" if meta.get("indexed_mux") and not meta["anchor"] else "-1",
        "-c:v",
        "copy",
        "-c:a",
        "flac",
        "-compression_level",
        # Use a faster lossless predictor for the two additional channels.
        "0" if out_channels == 8 else "2",
        "-sample_fmt",
        "s32",
        "-bits_per_raw_sample:a",
        "24",
        "-avoid_negative_ts",
        "disabled",
        "-flush_packets",
        "1",
        "-f",
        "matroska",
        "pipe:1",
    ]


@contextlib.contextmanager
def pipeline(meta, level_fd=None):
    """The MK2 32-bit process exchanges PCM with an independent 64-bit demuxer."""
    inputs = input_channels(meta["layout"])
    outputs = 8 if lossless_71(meta) else 6
    mix_args = [str(MIXER), meta["mode"], str(meta["volume"]), str(inputs)]
    if outputs == 8:
        mix_args.append("8")
    args = remix_command(meta, inputs, outputs)
    processes = []
    try:
        pcm, audio = socket.socketpair()
        with pcm, audio:
            extra = (
                {}
                if level_fd is None
                else {"pass_fds": (level_fd,), "env": {**os.environ, "JBL_LEVEL_PIPE": str(level_fd)}}
            )
            mixer = subprocess.Popen(mix_args, stdin=pcm, stdout=pcm, stderr=ERROR_FD, **extra)
            processes.append(mixer)
            mux = subprocess.Popen(
                args,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=ERROR_FD,
                pass_fds=(audio.fileno(),),
                env={**os.environ, "JBL_PCM_SOCKET": str(audio.fileno())},
            )
            processes.append(mux)
        yield mux.stdout, processes
    finally:
        for process in processes:
            if process.poll() is None:
                process.terminate()
        for process in processes:
            try:
                process.wait(timeout=0.7)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            if process.stdout:
                process.stdout.close()


def read_start(stream, processes):
    until = time.monotonic() + 5
    initial = bytearray()
    while len(initial) < STARTUP_BYTES:
        remaining = until - time.monotonic()
        if remaining <= 0 or not select.select([stream], [], [], remaining)[0]:
            break
        data = os.read(stream.fileno(), min(65536, STARTUP_BYTES - len(initial)))
        if not data:
            break
        initial.extend(data)
    if (
        len(initial) < 1024
        or not initial.startswith(bytes.fromhex("1a45dfa3"))
        or b"A_FLAC" not in initial
        or any(p.poll() not in (None, 0) for p in processes)
    ):
        raise PlaybackError("The temporary audio and video stream could not start.")
    return bytes(initial)


class StreamHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def headers_for_media(self, prefix_size=None):
        self.send_response(200 if prefix_size is None else 206)
        self.send_header("Content-Type", "video/x-matroska")
        if prefix_size is None:
            self.send_header("Accept-Ranges", "none")
        else:
            self.send_header("Content-Length", str(prefix_size))
            self.send_header("Content-Range", f"bytes 0-{prefix_size - 1}/*")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()

    def do_HEAD(self):
        if self.path != self.server.route:
            self.send_error(404)
            return
        self.headers_for_media()

    def do_GET(self):
        if self.path != self.server.route:
            self.send_error(404)
            return
        requested_range = self.headers.get("Range", "bytes=0-")
        if requested_range != "bytes=0-":
            prefix = re.fullmatch(r"bytes=0-([0-9]{1,6})", requested_range)
            if prefix and int(prefix[1]) < len(self.server.initial):
                size = int(prefix[1]) + 1
                self.headers_for_media(size)
                self.wfile.write(self.server.initial[:size])
            else:
                self.send_error(416)
            return
        # Kodi opens the same stream for format discovery and video playback.
        # Replay the first 12 MiB, then keep only the active sequential reader.
        # A paused Kodi reader can legitimately stop requesting data for minutes.
        # The owning playback worker exits on Stop or a different title.
        self.connection.settimeout(None)
        with self.server.reader_lock:
            if not hasattr(self.server, "replay"):
                self.server.replay = bytearray(self.server.initial)
                self.server.offset = 0
            if self.server.offset:
                self.send_error(410)
                return
            self.server.started.set()
        try:
            self.headers_for_media()
            pos = 0
            while True:
                with self.server.reader_lock:
                    cache = self.server.replay
                    offset = self.server.offset
                    if pos < offset:
                        break
                    if pos == offset + len(cache):
                        more = os.read(self.server.stream.fileno(), 65536)
                        if not more:
                            break
                        cache.extend(more)
                        if len(cache) > 12 * 1024 * 1024:
                            # A slow, abandoned discovery reader is allowed to drop out.
                            cut = 8 * 1024 * 1024
                            del cache[:cut]
                            self.server.offset += cut
                            offset += cut
                    data = bytes(cache[pos - offset : pos - offset + 65536])
                if not data:
                    break
                self.wfile.write(data)
                pos += len(data)
        except OSError:
            pass


class StreamServer(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False


def open_item(uri, position=None):
    result = rpc(
        "Player.Open",
        item={"file": uri},
        options={"resume": False if position is None else clock_at(position)},
    )
    if result != "OK":
        raise PlaybackError("Kodi did not accept the new playback item.")


def await_item(uri, seconds=9, expect_mix=None, have_captions=False):
    """Kodi can publish a new file URI while still reporting the previous streams."""
    until = time.monotonic() + seconds
    first_seen = None
    while time.monotonic() < until:
        with contextlib.suppress(PlaybackError):
            player = current_player()
            if player and player["uri"] == uri and player["audio"] and player["video"]:
                audio = player["audio"]
                accepted = expect_mix is None or (
                    audio.get("codec", "").lower() == "flac"
                    and audio.get("channels") == expect_mix
                    and audio.get("index") == 0
                    and (not have_captions or player["subtitle_count"] == 1)
                )
                if accepted:
                    if first_seen is None:
                        first_seen = time.monotonic()
                    elif time.monotonic() - first_seen > 0.45:
                        return player
                else:
                    first_seen = None
        time.sleep(0.16)
    raise PlaybackError("Kodi did not confirm playback of the expected mix or original track.")


def confirm_selection(player, track, enabled, subtitle_index, paused):
    """Allow Kodi to finish applying per-file defaults before confirming the tracks."""
    uri = player["uri"]
    deadline = time.monotonic() + 5.5
    stable_since = None
    last_change = -1
    attempts = {}
    last_error = None
    while time.monotonic() < deadline:
        time.sleep(0.19)
        try:
            state = current_player(strict=True)
        except PlaybackError as error:
            # Some passthrough → PCM changes briefly reject GetProperties.
            # A missing reading is never permission to send a player command.
            stable_since = None
            last_error = error
            continue
        if not state or state["id"] != player["id"] or state["uri"] != uri:
            raise PlaybackError("Playback changed. Your current selection was kept.")
        if type((state.get("audio") or {}).get("index")) is not int or state["speed"] not in (0, 1):
            stable_since = None
            continue
        wrong_audio = state["audio"]["index"] != track
        wrong_sub = enabled and (state.get("subtitle") or {}).get("index") != subtitle_index
        wrong_visibility = bool(state["subtitles"]) != enabled
        wrong_pause = paused and state["speed"] == 1
        now = time.monotonic()
        if not (wrong_audio or wrong_sub or wrong_visibility or wrong_pause):
            if stable_since is None:
                stable_since = now
            elif now - stable_since >= 0.68:
                return state
            continue
        stable_since = None
        if now - last_change < 0.55:
            continue
        # Change one explicit property per fresh read. A pause may be refused
        # while a DTS-HD decoder is closing even after FLAC has been reported.
        if wrong_audio:
            method, params = "Player.SetAudioStream", {"stream": track}
        elif wrong_sub:
            method, params = "Player.SetSubtitle", {"subtitle": subtitle_index, "enable": True}
        elif wrong_visibility:
            method, params = "Player.SetSubtitle", {"subtitle": "on" if enabled else "off"}
        else:
            method, params = "Player.PlayPause", {"play": False}
        if attempts.get(method, 0) >= 3:
            continue
        attempts[method] = attempts.get(method, 0) + 1
        last_change = now
        try:
            rpc(method, playerid=state["id"], **params)
            last_error = None
        except PlaybackError as error:
            last_error = error
    if last_error is not None:
        raise last_error
    raise PlaybackError("Kodi did not confirm the selected soundtrack, captions or pause state.")


def restore_item(meta, current):
    latest = current_player()
    if not latest or latest["uri"] != current["uri"] or latest["id"] != current["id"]:
        raise PlaybackError("Kodi's playback changed. Your current selection was kept.")
    position = min(meta["duration"] - 250, meta["anchor"] + latest["position"])
    open_item(meta["source"], position)
    restored = await_item(meta["source"])
    confirm_selection(
        restored, meta["track"], bool(meta["subtitles"]), meta.get("subtitle_index"), latest["speed"] == 0
    )


@contextlib.contextmanager
def local_stream(meta, gain):
    with contextlib.ExitStack() as stack:
        movie = None
        if Path(meta["path"]).suffix.lower() == ".mkv":
            try:
                movie = indexed.Movie(
                    meta, pipeline, inspect, read_start, 8 if lossless_71(meta) else 6, gain.fd
                )
            except (ValueError, OSError, PlaybackError, subprocess.SubprocessError):
                # Missing or unusual cue tables can still use the sequential path.
                pass
        if movie is not None:
            stack.callback(movie.close)
            meta.update(seekable=True, anchor=0)
            server = stack.enter_context(StreamServer(("127.0.0.1", 0), indexed.Handler))
            server.movie = movie
            server.started = movie.started
            server.error = movie.error
        else:
            meta["seekable"] = False
            stream, processes = stack.enter_context(pipeline(meta, gain.fd))
            server = stack.enter_context(StreamServer(("127.0.0.1", 0), StreamHandler))
            server.stream = stream
            server.initial = read_start(stream, processes)
            server.started = threading.Event()
            server.reader_lock = threading.Lock()
            server.error = lambda: any(p.poll() not in (None, 0) for p in processes)
        server.route = f"/{meta['token']}.mkv"
        yield server


def serve(meta):
    signal.signal(signal.SIGTERM, stop_worker)
    runtime()
    if (
        not re.fullmatch(r"[a-f0-9]{32}", meta["token"])
        or meta["mode"] not in MODES
        or meta["mode"] == "original"
        or type(meta["volume"]) is not int
        or not 1 <= meta["volume"] <= 32
        or approved_media(meta["source"], for_decode=True) != Path(meta["path"])
    ):
        raise PlaybackError("The temporary stream configuration was invalid.")
    marker = session_path(meta["token"])
    acknowledged = marker.with_suffix(".ready")
    try:
        with Follow(meta) as gain:
            with local_stream(meta, gain) as server:
                meta["url"] = f"http://127.0.0.1:{server.server_port}{server.route}"
                meta["expires"] = time.monotonic() + MAX_SESSION_SECONDS
                write_session(meta)
                http = threading.Thread(
                    target=server.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True
                )
                http.start()
                print(json.dumps({"url": meta["url"], "seekable": meta["seekable"]}), flush=True)
                sys.stdout.close()
                active = False
                last_position = None
                beginning = time.monotonic()
                last_match = beginning
                try:
                    while time.monotonic() < meta["expires"]:
                        time.sleep(0.5)
                        try:
                            playing = current_player()
                        except PlaybackError:
                            if time.monotonic() - last_match > 12:
                                break
                            continue
                        if playing and playing["uri"] == meta["url"]:
                            active = True
                            last_match = time.monotonic()
                            if acknowledged.exists() and server.started.is_set():
                                last_position = playing["position"]
                            if (
                                acknowledged.exists()
                                and server.started.is_set()
                                and playing.get("speed") == 1
                            ):
                                level = gain.update()
                                if level is not None:
                                    meta["reference_level"] = level
                                    with contextlib.suppress(OSError):
                                        write_session(meta)
                            if acknowledged.exists() and server.started.is_set() and server.error():
                                with contextlib.suppress(PlaybackError):
                                    restore_item(meta, playing)
                                break
                        elif active or time.monotonic() - beginning > 15:
                            if (
                                playing is None
                                and active
                                and last_position is not None
                                and acknowledged.exists()
                                and not server.error()
                                and time.monotonic() - last_match <= 3
                            ):
                                save_stop(meta, last_position)
                            break
                finally:
                    server.shutdown()
    finally:
        marker.unlink(missing_ok=True)
        acknowledged.unlink(missing_ok=True)


def begin_session(meta):
    worker = subprocess.Popen(
        [sys.executable, "-B", str(Path(__file__).resolve()), "_serve"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        worker.stdin.write(json.dumps(meta).encode())
        worker.stdin.close()
        if not select.select([worker.stdout], [], [], 16)[0]:
            raise PlaybackError("The temporary stream took too long to prepare.")
        result = json.loads(worker.stdout.readline())
        if "error" in result:
            raise PlaybackError(result["error"])
        if not STREAM_PATTERN.fullmatch(result["url"]):
            raise PlaybackError("The temporary stream address was invalid.")
        if result.get("seekable") is True:
            meta.update(seekable=True, anchor=0)
        return result["url"], worker
    except (OSError, ValueError, KeyError):
        worker.terminate()
        raise PlaybackError("The temporary stream could not start.") from None
    except PlaybackError:
        if worker.poll() is None:
            worker.terminate()
        raise
    finally:
        worker.stdout.close()


def unchanged(first, second):
    if (
        not second
        or first.get("subtitles") != second.get("subtitles")
        or (first.get("subtitle") or {}).get("index") != (second.get("subtitle") or {}).get("index")
        or (first["uri"], first["id"], first["speed"], first["audio"].get("index"))
        != (second["uri"], second["id"], second["speed"], second["audio"].get("index"))
    ):
        return False
    elapsed = 1000 * (second["seen"] - first["seen"]) * first["speed"]
    return abs(second["position"] - first["position"] - elapsed) < 1700


JUMPS = (-600, -120, -30, 0, 30, 120, 600)


def verify_auto(player, expected, mode):
    """Automatic restarts are restricted to verified decoded, ordinary file playback."""
    import auto_source

    if (
        type(expected) is not str
        or not re.fullmatch("[0-9a-f]{32}", expected)
        or mode not in ("surround-plus", "cinema-plus", "clear")
        or not player
        or not isinstance(player.get("audio"), dict)
        or type(player["audio"].get("channels")) is not int
        or player["audio"]["channels"] not in (1, 2, 6, 8)
        or (mode == "clear") != (player["audio"]["channels"] == 1)
        or player.get("speed") != 1
        or STREAM_PATTERN.fullmatch(player["uri"])
        or auto_source.expected_identity(player) != expected
        or previous_stop(player["uri"], player["total"])
        or player["total"] - player["position"] < 20000
        or rpc("XBMC.GetInfoBooleans", booleans=["Player.Passthrough"]).get("Player.Passthrough")
        is not False
        or not hdmi_pcm(player, mono_to_stereo=mode == "clear")
    ):
        raise PlaybackError("The original decoded soundtrack changed. Playback was left alone.")


def handoff_position(meta, before_open):
    """Use Kodi's latest clock once the enhanced stream has finished staging."""
    now = before_open["position"]
    if meta.get("seekable"):
        return now
    # Sequential streams open at the probed keyframe and cannot catch up.
    # Refuse an automatic rewind on slow startup or an unusually long GOP.
    if not 0 <= now - meta["anchor"] <= 3000:
        raise PlaybackError("The enhanced stream was too far behind. Kodi kept the original track.")
    return now


def switch(mode, volume, jump=0, resume=None, *, expected=None):
    if type(jump) is not int or jump not in JUMPS:
        raise PlaybackError("Choose a playback skip from the menu.")
    if resume is not None and (
        jump or mode == "original" or not isinstance(resume, str) or not re.fullmatch("[0-9a-f]{24}", resume)
    ):
        raise PlaybackError("Choose a valid stopping point.")
    runtime()
    with (RUNTIME / "switch.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise PlaybackError("Kodi is already switching listening modes.") from None
        player = current_player(strict=True)
        if expected is not None:
            if jump or resume is not None or not 1 <= volume <= 12:
                raise PlaybackError("Choose a supported Auto mode.")
            verify_auto(player, expected, mode)
        if not player and mode == "original" and not jump:
            return dict(ok=True, message="No enhanced video is active.")
        old = compatible_player(player)
        if old and resume is not None:
            raise PlaybackError("The enhanced player is already active.")
        if jump and (not old or old["mode"] != mode):
            raise PlaybackError("Playback changed. Refresh before skipping.")
        if mode == "original":
            if old:
                restore_item(old, player)
                forget_stop(old["source"], old["duration"])
            return dict(ok=True, message="Original audio is playing.")
        if jump and old and old.get("seekable"):
            position = max(0, player["position"] + 1000 * jump)
            if old["duration"] - position < 1500:
                raise PlaybackError("This skip would run past the end of the title.")
            rpc("Player.Seek", playerid=player["id"], value={"time": clock_at(position)})
            deadline = time.monotonic() + 6
            while time.monotonic() < deadline:
                time.sleep(0.25)
                updated = current_player()
                if not updated or player["uri"] != updated["uri"] or player["id"] != updated["id"]:
                    raise PlaybackError("Kodi changed titles during the skip.")
                if abs(updated["position"] - position) < 4500:
                    return dict(ok=True, message="Playback position updated.")
            raise PlaybackError("Kodi did not confirm the requested position.")
        if not jump and old and old["mode"] == mode:
            return dict(ok=True, message=f"{MODES[mode]} is already active.")
        if not all(os.access(path, os.X_OK) for path in (FFMPEG, MIXER)):
            raise PlaybackError("The local listening engine is missing its audio tools.")
        uri = old["source"] if old else player["uri"]
        path = approved_media(uri, for_decode=True)
        latest = current_player()
        if not unchanged(player, latest):
            raise PlaybackError("Kodi's playback changed. Choose a listening mode again.")
        position = latest["position"] + (old["anchor"] if old else 0)
        duration = old["duration"] if old else latest["total"]
        position = max(0, position + 1000 * jump)
        if resume is not None:
            position = resume_position(resume, old, uri, duration, mode)
        track = old["track"] if old else latest["audio"]["index"]
        video_index = old["video_index"] if old else latest["video"]["index"]
        channels = old["channels"] if old else latest["audio"]["channels"]
        if duration - position < 1500:
            raise PlaybackError("The video is too close to the end to switch modes.")
        subtitle = latest.get("subtitle") or {}
        use_sub = bool(latest.get("subtitles") and subtitle)
        sub_idx = old.get("subtitle_index") if old else subtitle.get("index")
        sub_count = old.get("subtitle_count", 0) if old else latest.get("subtitle_count", 0)
        source_codec = old.get("source_codec") if old else latest["audio"].get("codec")
        layout, anchor = inspect(
            path,
            track,
            video_index,
            position,
            channels,
            sub_idx if use_sub else None,
            sub_count,
            source_codec,
        )
        meta = dict(
            token=secrets.token_hex(16),
            source=uri,
            path=str(path),
            track=track,
            video_index=video_index,
            channels=channels,
            layout=layout,
            anchor=anchor,
            requested=position,
            duration=duration,
            mode=mode,
            volume=volume,
            source_codec=source_codec,
            content=old.get("content", "video") if old else latest.get("content", "video"),
            subtitles=use_sub,
            subtitle_index=sub_idx,
            subtitle_count=sub_count,
        )
        url, worker = begin_session(meta)
        try:
            before_open = current_player()
            if not unchanged(latest, before_open):
                raise PlaybackError("Kodi's playback changed. Your current selection was kept.")
            if expected is not None:
                verify_auto(before_open, expected, mode)
                position = handoff_position(meta, before_open)
            open_item(url, position if meta.get("seekable") else None)
            opened = await_item(
                url, seconds=15, expect_mix=8 if lossless_71(meta) else 6, have_captions=use_sub
            )
            confirmed = confirm_selection(
                opened, 0, use_sub, 0 if use_sub else None, before_open["speed"] == 0
            )
            if meta.get("seekable") and abs(confirmed["position"] - position) > 6000:
                rpc("Player.Seek", playerid=confirmed["id"], value={"time": clock_at(position)})
                time.sleep(0.5)
                checked = current_player()
                if not checked or checked["uri"] != url or abs(checked["position"] - position) > 7000:
                    raise PlaybackError("The current position could not be restored.")
            session_path(meta["token"]).with_suffix(".ready").touch()
        except (PlaybackError, OSError):
            with contextlib.suppress(PlaybackError):
                playing = current_player()
                if playing and playing["uri"] == url:
                    fallback = dict(meta, anchor=max(0, position - playing["position"]))
                    restore_item(fallback, playing)
            if worker.poll() is None:
                worker.terminate()
            raise
        return dict(ok=True, message=f"{MODES[mode]} is playing.")


PCM_PARAMS = Path("/proc/asound/card0/pcm3p/sub0/hw_params")


def hdmi_pcm(player, *, mono_to_stereo=False):
    """Only infer PCM for active decoded formats on this Ugoos' verified S24 path."""
    try:
        if not player:
            audio = [p for p in rpc("Player.GetActivePlayers") if p["type"] == "audio"]
            if len(audio) != 1:
                return {}
            data = rpc(
                "Player.GetProperties",
                playerid=audio[0]["playerid"],
                properties=["currentaudiostream", "speed"],
            )
            player = dict(audio=data["currentaudiostream"], speed=data["speed"])
        if player["speed"] != 1:
            return {}
        stream = player["audio"]
        codec = stream["codec"].lower()
        if not (
            codec.startswith("pcm_")
            or codec in ("flac", "mp3", "mp2", "aac", "aac_latm", "vorbis", "opus", "alac")
        ):
            return {}
        parameters = dict(
            line.split(": ", 1) for line in PCM_PARAMS.read_text().splitlines() if ": " in line
        )
        if parameters.get("format") != "S24_LE":
            return {}
        channels = int(parameters["channels"])
        rate = int(parameters["rate"].split()[0])
        # A mono source can have a two-channel S24 carrier before enhancement.
        # Keep ordinary source and transport status strict.
        source_width = stream["channels"]
        mono = mono_to_stereo and type(source_width) is int and source_width == 1 and channels == 2
        if (
            channels not in (2, 6, 8)
            or (channels != source_width and not mono)
            or rate not in (32000, 44100, 48000, 88200, 96000, 176400, 192000)
        ):
            return {}
        return dict(channels=channels, rate=rate)
    except (PlaybackError, OSError, ValueError, KeyError, TypeError, IndexError, AttributeError):
        return {}


def status():
    pcm = {}
    immersive = {}
    idle = False
    mode = "unknown"
    try:
        player = current_player(strict=True)
        if player is None:
            idle = not rpc("Player.GetActivePlayers")
        if player and STREAM_PATTERN.fullmatch(player["uri"]):
            active = session_for(player["uri"])
            if not active or active.get("mode") not in MODES or active["mode"] == "original":
                raise PlaybackError("Kodi is changing playback. Refresh in a moment.")
            mode = active["mode"]
        else:
            mode = "original"
            if player:
                import immersion

                immersive = immersion.status_for(player)
        pcm = hdmi_pcm(player)
        session = compatible_player(player)
        if mode != "original" and not session:
            mode = "unknown"
            raise PlaybackError("Kodi is changing playback. Refresh in a moment.")
        if session:
            return dict(
                available=True,
                mode=session["mode"],
                pcm=pcm,
                reason="",
                channels=8 if lossless_71(session) else 6,
                seekable=bool(session.get("seekable")),
                reference_level=session.get("reference_level", session["volume"]),
                position_ms=session["anchor"] + player["position"],
                duration_ms=session["duration"],
            )
        if not all(os.access(path, os.X_OK) for path in (FFMPEG, MIXER)):
            raise PlaybackError("The local listening engine is missing its audio tools.")
        return dict(
            available=True,
            mode="original",
            immersive=immersive,
            reason="",
            pcm=pcm,
            **previous_stop(player["uri"], player["total"]),
        )
    except (PlaybackError, ValueError, OSError, KeyError, TypeError) as error:
        reason = (
            str(error) if isinstance(error, PlaybackError) else "This playback source cannot be enhanced."
        )
        return dict(available=False, mode=mode, reason=reason, pcm=pcm, immersive=immersive, idle=idle)


def wait_voice():
    """Report only confirmed completion of a voice-enhanced playback session."""
    voice_modes = {"cinema-plus", "surround-plus", "voice", "clear", "night-cinema"}
    until = time.monotonic() + MAX_SESSION_SECONDS
    consecutive = 0
    failures = 0
    while time.monotonic() < until:
        try:
            player = current_player(strict=True)
            session = session_for(player["uri"]) if player else None
            if (
                player
                and STREAM_PATTERN.fullmatch(player["uri"])
                and (not session or session.get("mode") not in MODES or session.get("mode") == "original")
            ):
                raise PlaybackError("Temporary playback is unsettled.")
        except (OSError, ValueError, PlaybackError, KeyError, TypeError):
            consecutive = 0
            failures += 1
            if failures >= 7:
                return {"ended": False, "retryable": True}
            time.sleep(min(0.4 * 2 ** (failures - 1), 3))
            continue
        failures = 0
        if session and session.get("mode") in voice_modes:
            consecutive = 0
            path = session_path(session["token"])
            check_again = time.monotonic() + 8
            while path.exists() and time.monotonic() < check_again:
                time.sleep(0.4)
            continue
        consecutive += 1
        if consecutive >= 2:
            return {"ended": True}
        time.sleep(0.55)
    return {"ended": False}


def main():
    os.umask(0o077)
    arguments = sys.argv[1:]
    try:
        if arguments == ["_serve"]:
            serve(json.load(sys.stdin))
            return
        if arguments == ["status"]:
            result = status()
        elif arguments == ["wait-voice"]:
            result = wait_voice()
        elif len(arguments) == 4 and arguments[0] == "auto":
            result = switch(arguments[1], int(arguments[2]), expected=arguments[3])
        elif len(arguments) in (2, 3, 4, 5) and arguments[0] == "switch" and arguments[1] in MODES:
            volume = int(arguments[2]) if len(arguments) >= 3 else 6
            if not 1 <= volume <= 32:
                raise PlaybackError("Choose a listening volume from 1 to 32.")
            result = switch(
                arguments[1],
                volume,
                int(arguments[3]) if len(arguments) >= 4 else 0,
                arguments[4] if len(arguments) == 5 else None,
            )
        else:
            raise PlaybackError("Choose status or a supported switch mode.")
    except PlaybackError as error:
        result = {"error": str(error)}
    except WorkerStopped:
        return
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        result = {"error": "The local listening engine could not complete the request."}
    if not sys.stdout.closed:
        print(json.dumps(result), flush=True)


if __name__ == "__main__":
    main()
