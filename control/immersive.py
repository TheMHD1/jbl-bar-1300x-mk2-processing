"""A bounded native EQ projection of an isolated MK2/1300 soundtrack comparison."""

import asyncio
from contextlib import suppress
import json
import math
import re
import subprocess

import bar
from immersive_fit import fit, FREQUENCIES_HZ
import native
import playback
from player.immersion_formats import DESCRIPTIONS
import tune
import ugoos


TOKEN = re.compile("[a-f0-9]{32}")
ROOT = "cd " + playback.ROOT + " && exec python3 -B immersion.py "
LAYOUTS = {"5.1": 6, "5.1(side)": 6, "7.1": 8, "7.1.2": 10, "7.1.4": 12}
INVALID = "The local processor returned an incomplete measurement. Original audio was kept."


def valid(token):
    if type(token) is not str or TOKEN.fullmatch(token) is None:
        raise ValueError("Refresh the selected soundtrack.")
    return token


def command(args, timeout):
    try:
        out = ugoos.run(ROOT + args, timeout=timeout)
        result = json.loads(out)
    except (ValueError, subprocess.SubprocessError, OSError):
        raise RuntimeError("Could not reach the local soundtrack processor.") from None
    if type(result) is not dict:
        raise ValueError(INVALID)
    return result


async def check(token):
    return (await asyncio.to_thread(command, "check " + valid(token), 10)).get("ok") is True


async def wait_once(token):
    return await _watcher("wait " + valid(token))


async def wait_hold(phase, seconds):
    if phase not in ("waiting", "playing") or type(seconds) is not int or not 0 <= seconds <= 43200:
        raise ValueError("Invalid playback waiting state.")
    return await _watcher(f"hold {phase} {seconds}")


async def _watcher(action):
    # The finite observer exits on controller disconnection or manual return.
    process = await asyncio.create_subprocess_exec(
        *ugoos.ssh_args(),
        ROOT + action,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        data = await process.stdout.read(2048)
        if await asyncio.wait_for(process.wait(), 7):
            return {"retryable": True}
        return json.loads(data)
    finally:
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


async def wait(token):
    valid(token)
    for delay in (0, 1, 3, 6):
        if delay:
            await asyncio.sleep(delay)
        try:
            result = await wait_once(token)
        except (OSError, ValueError, asyncio.TimeoutError):
            continue
        if type(result) is dict and result.get("retryable") is not True:
            return result
    return {"ended": False}


def scope(state, track):
    """Verify bar and transport independently. A file label alone cannot select the mode."""
    native.require_target(state["device"])
    if (
        state.get("input") != "HDMI1"
        or state.get("personal") != "off"
        or state.get("muted") is not False
        or (type(state.get("level")) is not int or not 1 <= state["level"] <= 12)
    ):
        raise ValueError("Use HDMI 1 unmuted at volume 1 to 12, with Personal Listening off.")
    eq = state["eq"]
    if eq.get("active") != "0" or eq.get("frequencies") != bar.CENTER:
        raise ValueError("Choose a seven-band Customize EQ before matching.")
    tune.validate(eq["gains"])
    if state["pure"] not in ("0", "1"):
        raise ValueError("Check the JBL PureVoice state first.")
    stream = state.get("stream") or {}
    codec = track.get("codec")
    if (
        codec not in DESCRIPTIONS
        or not track.get("carrier")
        or stream.get("source") != "HDMI"
        or stream.get("is_streaming") != "true"
        or stream.get("is_atmos") not in ("true", "false")
    ):
        raise ValueError("Start an original multichannel Dolby or DTS title with Kodi passthrough.")
    if (
        codec in ("truehd_atmos", "eac3_ddp_atmos")
        and stream["is_atmos"] != "true"
        or codec.startswith(("dts", "dca"))
        and stream["is_atmos"] == "true"
    ):
        raise native.Conflict("The JBL and Kodi format readings disagree. Give HDMI a moment and refresh.")
    return (state["level"], int(state["pure"]), int(native.detached(state)))


def bounded(value, lo, hi):
    if type(value) not in (float, int) or not math.isfinite(value) or not lo <= value <= hi:
        raise ValueError(INVALID)
    return value


def array(row, key, lo, hi):
    values = row.get(key)
    if type(values) is not list or len(values) != len(FREQUENCIES_HZ):
        raise ValueError(INVALID)
    return [bounded(v, lo, hi) for v in values]


def project(state, track, report):
    step, voice, rear = scope(state, track)
    codec = track["codec"]
    r = report.get("reading")
    layout = report.get("layout")
    if (
        report.get("ok") is not True
        or report.get("codec") != codec
        or not isinstance(r, dict)
        or layout not in LAYOUTS
        or r.get("channels") != LAYOUTS[layout]
        or any(
            type(r.get(k)) is not int or r.get(k) != v
            for k, v in (("step", step), ("voice", voice), ("rear", rear))
        )
    ):
        raise ValueError(INVALID)
    frames = bounded(r.get("frames"), 48000, 13 * 48000)
    blocks = bounded(r.get("blocks"), 1, frames // 256)
    if type(frames) is not int or type(blocks) is not int or blocks != frames // 256:
        raise ValueError(INVALID)
    active = bounded(r.get("active"), 0, blocks)
    windows = bounded(r.get("windows"), 0, blocks // 16)
    peak = bounded(r.get("peak_db"), -140, 19)
    rms = bounded(r.get("rms_db"), -140, 19)
    detail = bounded(r.get("detail_db"), -1.5, 4.1)
    back = bounded(r.get("rear_db"), -1.5, 4.1)
    voice_delta = bounded(r.get("center_comparison_db"), -100, 100)
    center = bounded(r.get("center_blocks"), 0, blocks)
    weights = array(r, "weight", 0, 1e6)
    delta = array(r, "delta", -6, 6)
    # A static control cannot reproduce time-dependent gain. Keep the measured
    # spectral contrast, reserving most common gain for the live MK2 PCM modes.
    # The deliberately small broadband share fades out as the sample gets hotter.
    spare = min(1.0, max(0.0, (-peak - 3) / 9))
    common = 0.25 * max(0, detail) * spare
    target = []
    for f, d in zip(FREQUENCIES_HZ, delta):
        # Protect the sub region and transition through the low midrange.
        transition = min(1.0, max(0.0, (f - 125) / 375))
        difference = d - detail + common * transition
        if f <= 250:
            difference = min(0.0, difference)
        target.append(transition * max(-1.5, min(1.5, difference)))
    before = state["eq"]["gains"]
    enough = (
        windows >= 8
        and active >= 96
        and rms >= -68
        and sum(w > 0 for w, f in zip(weights, FREQUENCIES_HZ) if f >= 350) >= 4
    )
    confidence = [math.sqrt(w) if enough else 0 for w in weights]
    fitted = fit(before, target, confidence)
    gains = fitted["gains"]
    reason = "matched" if fitted["changed"] else "already_close" if enough else "insufficient_signal"
    summary = {
        "format": DESCRIPTIONS[codec],
        "layout": layout,
        "seconds": round(frames / 48000, 2),
        "bar_atmos": state["stream"]["is_atmos"] == "true",
        "voice": bool(voice),
        "rears": bool(rear),
        "reference_level": step,
        "detail_db": round(detail, 2),
        "rear_db": round(back, 2) if rear else None,
        "center_db": round(voice_delta, 2) if center >= 96 and voice else None,
        "before": before,
        "gains": gains,
        "result": reason,
        "model_error_before_db": round(fitted["weighted_rmse_before_db"], 4),
        "model_error_after_db": round(fitted["weighted_rmse_after_db"], 4),
        "model_peak_db": round(fitted["max_boost_db"], 4),
        "model_bass_peak_db": round(fitted["max_boost_below_100_db"], 4),
    }
    return gains, summary


def match(state, track):
    step, voice, rear = scope(state, track)
    token = valid(track.get("track_token"))
    result = command(f"measure {token} {step} {voice} {rear}", 55)
    if result.get("error"):
        raise ValueError(
            "Could not analyze that original track. Check passthrough and retry during playback."
        )
    return project(state, track, result)
