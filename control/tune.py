"""Small native adjustments with a persistent local undo record, no system modifications."""

import asyncio, json, sys
from bar import PRESETS, CENTER, ORIGINAL, DATA, eq, fetch, rear, read, connect, store, log, now, lock
from jbl_component import require_target
from status_upnp import identity
import aiohttp


def validate(g):
    if (
        not isinstance(g, list)
        or len(g) != 7
        or any(type(x) not in [int, float] or not -3 <= x <= 3 or (2 * x) % 1 for x in g)
    ):
        raise ValueError("Choose seven half-decibel steps between -3 and +3")
    return g


async def verify_eq(d, g):
    for seconds in [0.5, 0.8, 1.4]:
        await asyncio.sleep(seconds)
        s = await eq(d)
        if s["active"] == "0" and s["gains"] == g:
            return s
    raise RuntimeError("Unexpected EQ readback " + str(s))


async def change_eq(d, expected, gains):
    validate(expected)
    validate(gains)
    a = await eq(d)
    if a["active"] != "0" or a["gains"] != expected:
        raise RuntimeError("EQ changed elsewhere, refresh before applying")
    if expected == gains:
        return a
    log("begin-eq", before=expected, requested=gains)
    store("pending-eq.json", {"before": expected, "requested": gains, "time": now()})
    d.data["eq_preset_data"] = {
        "0": {"band": 7, "eq_id": "0", "eq_name": "CUSTOMIZE", "eq_payload": {"fs": CENTER, "gain": gains}}
    }
    await d.setActiveEQPreset("0")
    after = await verify_eq(d, gains)
    log("verified-eq", before=expected, after=after["gains"])
    store("last-eq.json", {"time": now(), "before": expected, "after": gains})
    (DATA / "pending-eq.json").unlink(missing_ok=True)
    return after


def valid_rear(s):
    r = s["rears"]
    if (
        len(r) != 2
        or {a["channel"] for a in r} != {"left", "right"}
        or any(a["docked"] is not False or a["status"] != "online" for a in r)
    ):
        raise ValueError("Both rears must be undocked and connected")
    if s["personal"] != "off" or s["rear"]["status"] != "detached":
        raise ValueError("Not in ordinary wireless surround mode")
    if not all(str(x["volume"]) == str(s["rear"]["volume"]) for x in r):
        raise ValueError("Rear status mismatch")
    return int(s["rear"]["volume"])


async def check_listening(d):
    require_target(await asyncio.to_thread(identity))
    s = await read(d)
    if s["level"] > 10 or s["level"] < 1 or s["muted"]:
        raise ValueError("Use a low, audible master volume to test")
    if s["input"] != "HDMI1":
        raise ValueError("HDMI 1 test path inactive")
    return s


async def change_rear(d, expected, level):
    if type(level) != int or level not in [1, 2, 3] or expected not in [1, 2, 3]:
        raise ValueError("Use LOW, MID or HIGH")
    s = await read(d)
    if valid_rear(s) != expected:
        raise ValueError("Rear settings changed, refresh first")
    if level == expected:
        return s["rears"]
    log("begin-rear", before=expected, requested=level)
    store("pending-rear.json", {"before": expected, "requested": level, "time": now()})
    # Same discrete rear volume field as the JBL One UI. Never cycle through Mute.
    from status_upnp import HOST

    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=4)) as sess:
        async with sess.post(
            "https://" + HOST + "/httpapi.asp",
            data="command=setRearSpeakerVolume&payload=" + json.dumps({"volume": str(level)}),
            ssl=d.sslcontext,
            allow_redirects=False,
        ) as response:
            if response.status != 200:
                raise RuntimeError("Rear control not available")
            msg = await response.json(content_type=None)
            if str(msg.get("error_code")) != "0":
                raise RuntimeError("Device rejected volume setting")
    for seconds in [0.5, 1, 1.5]:
        await asyncio.sleep(seconds)
        r = await rear(d)
        v = await fetch(d, "getRearSpeakerVolume")
        if (
            v["status"] == "detached"
            and int(v["volume"]) == level
            and len(r) == 2
            and all(x["volume"] == level and not x["docked"] for x in r)
        ):
            log("verified-rear", before=expected, after=level, channels=r)
            store("last-rear.json", {"time": now(), "before": expected, "after": level})
            (DATA / "pending-rear.json").unlink(missing_ok=True)
            return r
    raise RuntimeError("Rear level not confirmed. Refresh before further changes.")


async def run(action):
    d = await connect()
    if action == "read":
        s = await read(d)
    else:
        s = await check_listening(d)
        old = s["eq"]["gains"]
        if action == "test":
            if old != ORIGINAL:
                raise ValueError("Unexpected starting curve")
            try:
                print("Small cut", await change_eq(d, old, PRESETS["test-cut"]), flush=True)
                print(
                    "Legacy view", (await fetch(d, "getEQ"))["eq_setting"]["eq_payload"]["gain"], flush=True
                )
            finally:
                if (await eq(d))["gains"] == PRESETS["test-cut"]:
                    print("Restored", await change_eq(d, PRESETS["test-cut"], old))
        elif action == "high":
            print(await change_rear(d, 2, 3))
        elif action == "mid":
            print(await change_rear(d, 3, 2))
        elif action in PRESETS and action != "test-cut":
            print(await change_eq(d, old, PRESETS[action]))
        else:
            raise ValueError("Unknown profile")
        s = await read(d)
        log("readback", profile=action, snapshot=s)
    store("current.json", s)
    print(s["eq"], s["rear"], s["height"], s["level"], s["input"])


if __name__ == "__main__":
    with lock():
        asyncio.run(run(sys.argv[1] if len(sys.argv) > 1 else "read"))
