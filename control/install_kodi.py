"""Install this one Kodi script add-on and private LAN pairing card."""

import io, tarfile, hashlib, time
from pathlib import Path
import ugoos

HOME = Path(__file__).resolve().parent
ADDON = "script.jbl1300x.companion"
REMOTE = "/storage/.kodi"
FILES = ["default.py", "addon.xml", "resources/icon.png"]


def deploy():
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as t:
        for filename in FILES:
            t.add(HOME / "kodi" / ADDON / filename, arcname=filename)
    folder = REMOTE + "/addons/" + ADDON
    config = REMOTE + "/userdata/addon_data/" + ADDON
    ugoos.run(
        f"set -e; umask 077; test ! -e {folder}; test ! -e {config}; mkdir {folder} {config}; cd {folder}; tar -xf -",
        buf.getvalue(),
    )
    ugoos.run(
        f"set -e; umask 077; cat > {config}/connection.json; chmod 600 {config}/connection.json",
        (HOME / "state/connection.json").read_bytes(),
    )
    for name in FILES:
        assert (
            hashlib.sha256((HOME / "kodi" / ADDON / name).read_bytes()).hexdigest()
            == ugoos.run(f"sha256sum {folder}/{name}").decode().split()[0]
        )
    ugoos.run('kodi-send --action="UpdateLocalAddons"')
    print("Installed", ADDON)


def check():
    data = ugoos.call(("Addons.GetAddonDetails", {"addonid": ADDON, "properties": ["enabled", "version"]}))[
        0
    ]["addon"]
    print(data)
    if not data["enabled"]:
        print(ugoos.call(("Addons.SetAddonEnabled", {"addonid": ADDON, "enabled": True})))
    ugoos.run('kodi-send --action="RunScript(%s,selftest)"' % ADDON)
    for i in range(14):
        time.sleep(1)
        msg = (
            ugoos.run("cat /storage/.kodi/temp/jbl1300x-selftest.txt 2>/dev/null || true").decode().strip()
        )
        if msg == "ok JBL Bar 1300X 25.52.31.80.00":
            print(msg)
            return
    raise RuntimeError("Kodi did not confirm connection")


if __name__ == "__main__":
    deploy()
    time.sleep(1)
    check()
