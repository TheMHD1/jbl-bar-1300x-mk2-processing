"""Bounded, device-specific, opt-in application of JBL One sound settings."""

import asyncio, hashlib, json, copy
from tune import change_eq, change_rear, valid_rear, validate
from bar import DATA, PRESETS, store, log, now, read, fetch
from jbl_component import require_target
from status_upnp import HOST
import aiohttp


class Conflict(Exception):
    pass


def subset(s):
    return {
        "active": s["eq"]["active"],
        "eq": s["eq"]["gains"],
        "rear": int(s["rear"]["volume"]),
        "smart": s["smart"] == "on",
        "pure": s["pure"] == "1",
        "personal": s["personal"] == "on",
    }


def fingerprint(s):
    stamp = [
        subset(s),
        s["input"],
        sorted([(r["channel"], r["docked"], r["status"]) for r in s["rears"]]),
        s["level"],
        s["muted"],
    ]
    return hashlib.sha256(json.dumps(stamp, sort_keys=True).encode()).hexdigest()[:20]


def saved(name):
    f = DATA / name
    return json.loads(f.read_text()) if f.is_file() else None


def profiles():
    result = {n: g for n, g in PRESETS.items() if n not in ("test-cut", "original")}
    mix = saved("my_mix.json")
    if mix:
        result["my_mix"] = validate(mix["gains"])
    return result


VIDEO_INPUTS = {"HDMI1", "HDMI2", "HDMI3", "TV"}
SCENES = {
    "movie": ("balanced", True, True),
    "music": ("music", False, False),
    "standard": ("neutral", False, False),
}


def detached(s):
    rows = s.get("rears", [])
    return (
        len(rows) == 2
        and {a.get("channel") for a in rows} == {"left", "right"}
        and all(a.get("docked") is False and a.get("status") == "online" for a in rows)
        and s["rear"].get("status") == "detached"
    )


def scene_target(s, value):
    if type(value) != str or value not in (*SCENES, "match"):
        raise ValueError("Choose an available JBL sound mode")
    if s["personal"] != "off":
        raise ValueError("Exit Personal Listening before selecting a sound mode")
    wired = s["input"] in VIDEO_INPUTS
    if value == "match":
        value = "movie" if wired else "music"
    if not wired and value == "movie":
        raise ValueError("Select HDMI or TV for Movie mode")
    preset, smart, pure = SCENES[value]
    result = subset(s)
    result["eq"] = PRESETS[preset]
    if wired:
        result.update(smart=smart, pure=pure)
        if value == "movie" and detached(s) and result["rear"] in (1, 2, 3):
            result["rear"] = 3
    return result


def target(s, action, value):
    base = subset(s)
    wanted = dict(base)
    if action == "eq":
        wanted["eq"] = validate(value)
    elif action == "profile":
        if not isinstance(value, str) or value not in profiles():
            raise ValueError("Unknown sound profile")
        wanted["eq"] = profiles()[value]
    elif action == "scene":
        wanted = scene_target(s, value)
    elif action == "rear":
        if type(value) != int or value not in (1, 2, 3):
            raise ValueError("Select Low, Mid or High")
        wanted[action] = value
    elif action in ("smart", "pure", "personal"):
        if action == "pure" and base["personal"]:
            raise ValueError("Exit Personal Listening to change PureVoice")
        if type(value) != bool:
            raise ValueError("Pick On or Off")
        wanted[action] = value
    elif action == "original":
        original = saved("baseline.json")
        if not original:
            raise ValueError("The saved JBL settings are unavailable")
        if s["input"] not in VIDEO_INPUTS and original["input"] in VIDEO_INPUTS:
            raise ValueError("Select HDMI or TV to restore the original listening modes")
        wanted = subset(original)
        if not detached(s):
            wanted["rear"] = base["rear"]
    elif action == "undo":
        undo = saved("undo.json")
        if not undo or undo["after"] != base or undo.get("source", s["input"]) != s["input"]:
            raise Conflict("Audio settings changed. Refresh and choose a profile.")
        wanted = undo["before"]
    else:
        raise ValueError("Unsupported operation")
    if wanted["active"] != base["active"] or (base["eq"] != wanted["eq"] and base["active"] != "0"):
        raise ValueError("Choose Customize in JBL One first")
    if wanted["eq"] != base["eq"]:
        validate(base["eq"])
        validate(wanted["eq"])
    if wanted["rear"] != base["rear"]:
        if wanted["rear"] not in [1, 2, 3] or base["rear"] not in [1, 2, 3]:
            raise ValueError("Use the remote to unmute the rears first")
        if not base["personal"]:
            valid_rear(s)
        if wanted["personal"]:
            raise ValueError("Exit Personal Listening before changing rear level")
    if wanted["personal"] and not base["personal"]:
        valid_rear(s)
    return wanted


async def switch(d, name, value):
    if name == "pure":
        await d.setPureVoice(value)
    elif name == "personal":
        await d.setNightMode(value)
    elif name == "smart":
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=5)) as session:
            async with session.post(
                "https://" + HOST + "/httpapi.asp",
                data="command=setSmartMode&payload=" + json.dumps({"status": "on" if value else "off"}),
                ssl=d.sslcontext,
                allow_redirects=False,
            ) as resp:
                if resp.status != 200 or str((await resp.json(content_type=None)).get("error_code")) != "0":
                    raise RuntimeError("Smart Mode was not accepted")
    else:
        raise ValueError("Unsupported switch")
    command, field, truth = {
        "smart": ("getSmartMode", "status", "on"),
        "personal": ("getPersonalListeningMode", "status", "on"),
        "pure": ("getPureVoiceState", "purevoice_state", "1"),
    }[name]
    for wait in [0.5, 1, 1.25]:
        await asyncio.sleep(wait)
        if (await fetch(d, command)).get(field) == (truth if value else ("0" if name == "pure" else "off")):
            return
    raise RuntimeError("State change not confirmed. Please refresh.")


def decorate(s):
    result = copy.deepcopy(s)
    last = saved("undo.json")
    backup = saved("baseline.json")
    result.update(
        revision=fingerprint(s),
        profiles=profiles(),
        undo_available=bool(
            last and last.get("after") == subset(s) and last.get("source", s["input"]) == s["input"]
        ),
        backup_available=bool(backup),
        rear_restore_pending=bool(backup and not detached(s) and subset(backup)["rear"] != subset(s)["rear"]),
        matched_mode="movie" if s["input"] in VIDEO_INPUTS else "music",
        video_input=s["input"] in VIDEO_INPUTS,
    )
    return result


async def apply(d, action, value, revision):
    before = await read(d)
    require_target(before["device"])
    if fingerprint(before) != revision:
        raise Conflict("The bar changed since the last reading. Refresh before applying.")
    if action == "save_mix":
        if before["eq"]["active"] != "0":
            raise ValueError("Select Customize first")
        store("my_mix.json", {"gains": validate(before["eq"]["gains"]), "at": now()})
        return before
    current = subset(before)
    goal = target(before, action, value)
    if current == goal:
        return before
    if before["level"] > 12:
        raise ValueError("Lower the bar to 12 or below before switching sound profiles")
    if before["muted"] and goal["personal"] != current["personal"]:
        raise ValueError("Personal Listening requires an unmuted bar")
    order = (
        ["personal", "eq", "rear", "smart", "pure"]
        if current["personal"]
        else ["eq", "rear", "smart", "pure", "personal"]
    )
    entering = not current["personal"] and goal["personal"]
    exiting = current["personal"] and not goal["personal"]
    # The original 1300X suppresses PureVoice while Personal Listening is on
    # and reports its previous setting when the normal path returns.
    changes = [k for k in order if current[k] != goal[k] and not (entering and k == "pure")]
    if exiting and action in ("undo", "original") and "pure" not in changes:
        changes.append("pure")
    expected = dict(current)
    record = {"time": now(), "action": action, "before": current, "goal": goal, "source": before["input"]}
    store("transaction.json", record)
    log("apply-request", request=record)
    observed = before
    try:
        for name in changes:
            seen = subset(observed)
            if seen[name] == goal[name]:
                continue
            if seen[name] != expected[name]:
                raise Conflict("Other controls changed. Refresh and try again.")
            if name == "eq":
                await change_eq(d, seen[name], goal[name])
            elif name == "rear":
                await change_rear(d, seen[name], goal[name])
            else:
                await switch(d, name, goal[name])
            observed = await read(d)
            received = subset(observed)
            if received[name] != goal[name]:
                raise RuntimeError("JBL did not confirm the new setting")
            if name == "personal":
                expected["pure"] = received["pure"]
                if action == "personal":
                    goal["pure"] = received["pure"]
            if (
                observed["level"] != before["level"]
                or observed["muted"] != before["muted"]
                or observed["input"] != before["input"]
            ):
                raise Conflict("Source or volume changed. Stopped applying settings.")
        if subset(observed) != goal:
            raise Conflict("Another sound setting changed. Review live state.")
    except Exception:
        try:
            observed = await read(d)
            actual = subset(observed)
            store("current.json", observed)
            if actual != current and all(actual[k] in (current[k], goal[k]) for k in current):
                store("undo.json", {**record, "after": actual})
            log("apply-incomplete", actual=actual)
        except Exception:
            log("verify-unavailable")
        raise
    store("current.json", observed)
    store("undo.json", {**record, "after": goal})
    log("apply-verified", before=current, after=goal)
    (DATA / "transaction.json").unlink(missing_ok=True)
    return observed
