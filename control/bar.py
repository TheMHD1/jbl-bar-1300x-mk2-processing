"""JBL 1300 native controls using the user's installed component, with verified readback."""

import asyncio, json, fcntl, math, contextlib
from datetime import datetime
from pathlib import Path
from jbl_component import connect
from status_upnp import identity, transport

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "state"
DATA.mkdir(mode=0o700, exist_ok=True)
CENTER = [125, 250, 500, 1000, 2000, 4000, 8000]
ORIGINAL = [3, 0, 0, 0, 0, 0, 0]
PRESETS = {
    "original": ORIGINAL,
    "neutral": [0, 0, 0, 0, 0, 0, 0],
    "balanced": [2, -1, -0.5, 0, 1, 0.5, 0],
    "dialogue": [1, -1, -0.5, 0.5, 1.5, 1, 0],
    "detail": [1.5, -0.5, 0, 0, 0.5, 1, 0.5],
    "music": [2, -0.5, 0, 0, 0, 0.5, 0.5],
    "late": [0, -1, -0.5, 0.5, 1, 0, 0],
    "test-cut": [3, -0.5, 0, 0, 0, 0, 0],
}


def now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def store(name, obj, unique=False):
    p = DATA / name
    if unique:
        with p.open("x") as f:
            json.dump(obj, f, indent=2)
    else:
        tmp = p.with_suffix(".partial")
        tmp.write_text(json.dumps(obj, indent=2))
        tmp.replace(p)


def log(action, **kwargs):
    with (DATA / "events.jsonl").open("a") as f:
        f.write(json.dumps(dict(at=now(), action=action, **kwargs)) + "\n")


@contextlib.contextmanager
def lock():
    with (DATA / "lock").open("a") as f:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


async def eq(d):
    data = await d.getEQPresets()
    key = data.get("eq_active_id")
    custom = data.get("eq_preset_data", {}).get("0", {})
    body = custom.get("eq_payload", {})
    gains = body.get("gain", [])
    if (
        key is None
        or custom.get("band") != 7
        or body.get("fs") != CENTER
        or len(gains) != 7
        or any(type(x) not in (float, int) or not math.isfinite(x) for x in gains)
    ):
        raise ValueError("Incomplete or unexpected EQ reply")
    return {"active": key, "frequencies": body["fs"], "gains": gains}


async def fetch(d, key):
    obj = await asyncio.wait_for(d._getCommand(key), 4)
    if obj.get("error_code") not in ["0", 0]:
        raise ValueError(key + " unavailable")
    return obj


async def rear(d):
    r = await fetch(d, "getRearSpeakerStatus")
    return [
        {k: s.get(k) for k in ["channel", "status", "docked", "charging", "volume"]}
        | {"battery": s.get("capicity", s.get("capacity"))}
        for s in r["rears"]
    ]


async def read(d, full=True):
    s = {
        "at": now(),
        "eq": await eq(d),
        "rears": await rear(d),
        "input": (await fetch(d, "getMediaSource")).get("media_source"),
    }
    vol = await fetch(d, "getVolumeLevel")
    s.update(level=int(vol["volume_level"]), muted=vol["mute_status"] == "1")
    stream = (await fetch(d, "getStreamingStatus")).get("status", {})
    s["stream"] = {k: stream.get(k) for k in ["source", "is_streaming", "is_atmos"]}
    for k, key, prop in [
        ("smart", "getSmartMode", "status"),
        ("personal", "getPersonalListeningMode", "status"),
        ("pure", "getPureVoiceState", "purevoice_state"),
    ]:
        s[k] = (await fetch(d, key))[prop]
    if full:
        s["device"] = await asyncio.to_thread(identity)
        s["transport"] = await asyncio.to_thread(transport)
        s["sync"] = (await fetch(d, "getAudioSync")).get("audio_sync")
        for k, key in [("rear", "getRearSpeakerVolume"), ("height", "getAtmosLevel")]:
            r = await fetch(d, key)
            s[k] = {a: b for a, b in r.items() if a in ["atmos_level", "status", "volume"]}
    return s


async def main():
    with lock():
        d = await connect()
        s = await read(d)
        if not (DATA / "baseline.json").exists():
            store("baseline.json", s, True)
        store("current.json", s)
        print(json.dumps(s, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
