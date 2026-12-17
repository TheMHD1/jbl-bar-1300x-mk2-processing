"""Verified Kodi HDMI keepalive values on the paired CoreELEC installation."""

import ugoos


SETTING = "audiooutput.streamsilence"
INSTALLED = 10


def options():
    # Always is a special value chosen by the running Kodi build. Discover it
    # from its enum instead of treating a large sentinel as a minute count.
    response = ugoos.call(
        ("Settings.GetSettings", dict(level="expert", filter={"section": "system", "category": "audio"}))
    )[0]
    settings = [x for x in response.get("settings", []) if x.get("id") == SETTING]
    if len(settings) != 1 or settings[0].get("enabled") is not True or settings[0].get("type") != "integer":
        raise RuntimeError("Kodi does not expose the verified keepalive control.")
    entry = settings[0]
    current = entry["value"]
    choices = [x for x in entry.get("options", []) if x.get("label") == "Always"]
    if len(choices) != 1 or type(choices[0].get("value")) is not int:
        raise RuntimeError("The Kodi keepalive choices changed.")
    always = choices[0]["value"]
    if type(current) is not int or not (current == always or 0 <= current <= 10) or not 10 < always < 2**31:
        raise RuntimeError("Unexpected HDMI keepalive value.")
    if not any(x.get("value") == INSTALLED and x.get("label") == "10 Minutes" for x in entry["options"]):
        raise RuntimeError("The installed Kodi timeout is unavailable.")
    return current, always


def read():
    result = ugoos.call(("Settings.GetSettingValue", dict(setting=SETTING)))[0]["value"]
    if type(result) is not int:
        raise RuntimeError("Invalid HDMI keepalive readback.")
    return result


def change(expected, new):
    current, always = options()
    if (
        type(expected) is not int
        or type(new) is not int
        or {expected, new} != {INSTALLED, always}
        or current != expected
    ):
        raise RuntimeError("The HDMI keepalive changed before the operation.")
    applied, check = ugoos.call(
        ("Settings.SetSettingValue", dict(setting=SETTING, value=new)),
        ("Settings.GetSettingValue", dict(setting=SETTING)),
    )
    if applied is not True or type(check.get("value")) is not int or check["value"] != new:
        raise RuntimeError("Kodi did not confirm the HDMI keepalive.")


def idle_change(expected, new):
    """Check player ownership and the enum again on the Ugoos immediately before a write."""
    import json
    import playback

    current, always = options()
    if (
        type(expected) is not int
        or type(new) is not int
        or {expected, new} != {INSTALLED, always}
        or current != expected
    ):
        raise ValueError("Keep audio device alive was changed separately. Your choice was kept.")
    snippet = """import engine,json
setting="audiooutput.streamsilence"
def value():
 return engine.rpc("Settings.GetSettingValue",setting=setting)["value"]
if value()!=OLD:
 print(json.dumps({"state":"changed"}))
elif engine.rpc("Player.GetActivePlayers"):
 print(json.dumps({"state":"busy"}))
else:
 accepted=engine.rpc("Settings.SetSettingValue",setting=setting,value=NEW)
 print(json.dumps({"state":"verified" if accepted is True and value()==NEW else "unknown"}))
"""
    data = ugoos.run(
        "cd " + playback.ROOT + " && python3 -B -",
        f"OLD={expected}\nNEW={new}\n".encode() + snippet.encode(),
    )
    status = json.loads(data).get("state")
    if status == "busy":
        raise BlockingIOError("Kodi is playing media.")
    if status != "verified":
        raise RuntimeError("Could not confirm the idle HDMI setting.")
