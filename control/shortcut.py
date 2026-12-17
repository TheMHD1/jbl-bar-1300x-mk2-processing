"""One named entry in Kodi Favourites. Do not modify the skin or keymaps."""

import argparse
import json
from pathlib import Path
import time

import ugoos
from install_kodi import ADDON

ITEM = dict(
    type="script",
    path=ADDON,
    title="JBL Bar 1300X",
    thumbnail=f"special://home/addons/{ADDON}/resources/icon.png",
)
RECORD = Path(__file__).resolve().parent / "state/installed-favourite.json"


def read():
    response = ugoos.call(("Favourites.GetFavourites", dict(properties=["path", "thumbnail"])))[0]
    items = response.get("favourites") or []
    if response.get("limits", {}).get("total") != len(items):
        raise RuntimeError("Incomplete Favourites state")
    return items


def matches(row):
    return (
        row.get("type") == "script"
        and str(row.get("path", "")).removeprefix("script://").rstrip("/") == ADDON
    )


def installed():
    return any(matches(row) for row in read())


def change(enable):
    if ugoos.status()["players"]:
        raise RuntimeError("Finish playback before changing shortcuts")
    rows = read()
    related = [x for x in rows if matches(x) or x.get("title") == ITEM["title"]]
    if enable and related:
        if len(related) == 1 and matches(related[0]):
            return "Existing shortcut kept"
        raise RuntimeError("Another favourite has this name")
    if not enable:
        if not RECORD.exists():
            return "No managed shortcut"
        if not related:
            RECORD.unlink()
            return "Already absent"
        if len(related) != 1 or not matches(related[0]) or related[0] != json.loads(RECORD.read_text()):
            return "Saved shortcut has changed. Kept the owner's version."
    if ugoos.status()["players"] or read() != rows:
        raise RuntimeError("Kodi state changed")
    # This Kodi method toggles an exact path, so it must not be called twice
    # without checking whether the earlier operation has already succeeded.
    if ugoos.call(("Favourites.AddFavourite", dict(ITEM)))[0] != "OK":
        raise RuntimeError("Kodi did not acknowledge the change")
    time.sleep(0.3)
    after = read()
    active = [x for x in after if matches(x)]
    others = [x for x in after if not matches(x)]
    if others != [x for x in rows if not matches(x)] or len(active) != int(enable):
        raise RuntimeError("Could not confirm the single shortcut change")
    if enable:
        if active[0].get("title") != ITEM["title"]:
            raise RuntimeError("Unexpected shortcut")
        RECORD.write_text(json.dumps(active[0], indent=2) + "\n")
        return "JBL favourite installed and verified"
    RECORD.unlink(missing_ok=True)
    return "Removed only the managed JBL shortcut"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("status", "add", "remove"), default="status", nargs="?")
    action = parser.parse_args().action
    if action == "status":
        print("JBL favourite installed", installed())
    else:
        print(change(action == "add"))
