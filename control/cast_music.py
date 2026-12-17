"""Play one locally processed music track on the JBL Wi-Fi receiver."""

import argparse
import contextlib
import json
import logging
import os
from pathlib import Path
import re
import select
import shutil
import subprocess as sp
import tempfile
import time
from pychromecast.controllers.media import APP_MEDIA_RECEIVER
import playback
import ugoos
from check_api import request
from cast_device import receiver, summary

BASE = Path(__file__).resolve().parent
MODES = ("details", "voice", "clear", "night-cinema", "bass-focus")
TYPES = {
    ".flac": "flac",
    ".mp3": "mp3",
    ".wav": "wav",
    ".ogg": "ogg",
    ".opus": "ogg",
    ".aac": "aac",
    ".m4a": "mov",
}
MAX_AUDIO = 512 * 1024 * 1024


def prepare(source, target):
    cmd = ["/usr/bin/ffmpeg", "-nostdin", "-v", "error"]
    if source is None:
        cmd += [
            "-f",
            "lavfi",
            "-i",
            "aevalsrc=0.0018*sin(2*PI*335*t)*sin(PI*t)*sin(PI*t)|0.0018*sin(2*PI*503*t)*sin(PI*t)*sin(PI*t):sample_rate=48000:d=12:c=stereo",
        ]
    else:
        path = Path(source).resolve(strict=True)
        fmt = TYPES.get(path.suffix.lower())
        if not path.is_file() or fmt is None:
            raise ValueError("Choose a supported local audio file")
        cmd += ["-protocol_whitelist", "file", "-format_whitelist", fmt]
        if fmt == "mov":
            cmd += ["-enable_drefs", "0"]
        cmd += ["-i", str(path)]
    cmd += [
        "-map",
        "0:a:0",
        "-map_metadata",
        "-1",
        "-map_chapters",
        "-1",
        "-ar",
        "48000",
        "-ac",
        "2",
        "-c:a",
        "flac",
        "-sample_fmt",
        "s32",
        "-bits_per_raw_sample:a",
        "24",
        "-f",
        "flac",
        "pipe:1",
    ]
    result = sp.run(cmd, stdout=target, stderr=sp.DEVNULL, timeout=500)
    if result.returncode or not 64 <= target.tell() <= MAX_AUDIO:
        raise ValueError("The track could not be converted or exceeds 512 MiB")
    return target.tell()


@contextlib.contextmanager
def rendered(source, mode, step, verify=False, root=playback.ROOT):
    if root != playback.ROOT and not re.fullmatch(re.escape(playback.ROOT) + r"\.stage-\d{19}", root):
        raise ValueError("Unexpected player path")
    if verify and source is not None:
        raise ValueError("Verification uses only the quiet test")
    with tempfile.TemporaryFile() as clip:
        size = prepare(source, clip)
        clip.seek(0)
        worker = sp.Popen(ugoos.ssh_args() + [playback._env_prefix() + "cd " + root + " && python3 -B cast_render.py"], stdin=-1, stdout=-1)
        try:
            worker.stdin.write(
                (json.dumps(dict(mode=mode, volume=step, bytes=size, verify=verify)) + "\n").encode()
            )
            shutil.copyfileobj(clip, worker.stdin)
            worker.stdin.flush()
            if not select.select([worker.stdout], [], [], 920)[0]:
                raise TimeoutError("Track preparation timed out")
            line = worker.stdout.readline()
            if not line:
                raise RuntimeError("The Ugoos could not render this track")
            ready = json.loads(line)
            if (ready.get("channels"), ready.get("bits"), ready.get("rate")) != (2, 24, 48000):
                raise ValueError("Unexpected render format")
            cast_host = os.environ.get("JBL_CAST_HOST") or os.environ.get("UGOOS_HOST", "")
            if not verify and (
                not cast_host
                or not re.fullmatch(
                    r"http://" + re.escape(cast_host) + r":\d{1,5}/[a-f0-9]{40}\.flac",
                    ready.get("url", ""),
                )
            ):
                raise ValueError("Unexpected media address")
            yield ready
        finally:
            with contextlib.suppress(OSError):
                worker.stdin.close()
            try:
                worker.wait(4)
            except sp.TimeoutExpired:
                worker.terminate()
                worker.wait(3)
            if not verify:
                line = worker.stdout.readline()
                if line:
                    summary = json.loads(line)
                    print("Local bytes read by JBL", summary.get("bytes_sent", 0), flush=True)
            worker.stdout.close()


def check():
    x = request()
    if (
        x["input"] != "HDMI1"
        or not 1 <= x["level"] <= 10
        or x["muted"]
        or x["personal"] != "off"
        or ugoos.status()["players"]
    ):
        raise RuntimeError("Start from HDMI 1 with Kodi idle, Personal off and master 1 to 10")
    return x["level"]


def play(cc, media, length):
    mc = cc.media_controller
    if cc.status.app_id or not 0 < cc.status.volume_level <= 0.32 or cc.status.volume_muted:
        raise RuntimeError("Cast is busy or its master level is outside the playback range")
    print("Starting the private 24-bit stereo track", flush=True)
    mc.play_media(media, "audio/flac", title="JBL listening", stream_type="BUFFERED")
    own = False
    start = time.monotonic()
    try:
        last_state = None
        began = False
        while time.monotonic() - start < length:
            state = mc.status
            if state.content_id and state.content_id != media:
                raise RuntimeError("A different Cast track took over. Leaving it alone.")
            if state.content_id == media:
                own = True
                if state.player_state != last_state:
                    print(
                        "Receiver",
                        state.player_state,
                        "position",
                        round(state.current_time or 0, 1),
                        flush=True,
                    )
                    last_state = state.player_state
                if state.player_state == "PLAYING":
                    began = True
                if state.player_state == "IDLE" and began:
                    break
            if not began and time.monotonic() - start > 16:
                break
            if began and not cc.status.app_id:
                break
            if cc.status.volume_level > 0.32:
                break
            time.sleep(0.25)
        if not began:
            raise RuntimeError("The Cast receiver did not confirm the track")
    finally:
        if own and mc.status.content_id == media and cc.status.app_id == APP_MEDIA_RECEIVER:
            cc.quit_app(timeout=5)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--demo", action="store_true", help="play a quiet 12-second stereo check")
    group.add_argument("--verify", action="store_true", help="check all five paths without playback")
    group.add_argument("--file", type=Path, help="local FLAC, WAV, MP3, AAC, M4A, OGG or Opus file")
    parser.add_argument("--mode", choices=MODES, default="details")
    args = parser.parse_args()
    logging.disable(logging.WARNING)
    if args.verify:
        for mode in MODES:
            with rendered(None, mode, 6, True) as report:
                print(mode, report)
        return
    volume = check()
    with rendered(args.file, args.mode, volume) as item:
        print("Prepared on Ugoos", args.mode, item["bytes"], "bytes")
        if volume != check():
            raise RuntimeError("Listening level changed")
        with receiver() as cc:
            print("Receiver before", summary(cc), flush=True)
            try:
                play(cc, item["url"], 36 if args.demo else 14370)
            finally:
                time.sleep(1.2)
                state = request()
                print("After", state["input"], "master", state["level"], flush=True)
                # Restore the initial input only if another sender did not take over.
                if (
                    state["input"] == "C4A"
                    and not cc.status.app_id
                    and state["level"] == volume
                    and not ugoos.status()["players"]
                ):
                    sp.run(
                        [str(BASE / ".venv/bin/python"), "-B", str(BASE / "return_hdmi.py"), state["input"]],
                        check=True,
                        timeout=30,
                    )
                check_state = request()
                print(
                    "Current input",
                    check_state["input"],
                    "stream",
                    check_state["stream"].get("source"),
                    "master",
                    check_state["level"],
                    "PureVoice",
                    check_state["pure"],
                    flush=True,
                )


if __name__ == "__main__":
    main()
