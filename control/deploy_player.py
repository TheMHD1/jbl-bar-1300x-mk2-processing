import hashlib, io, tarfile, time, sys, re
from pathlib import Path
from playback import ROOT, status
import ugoos

BASE = Path(__file__).resolve().parent


def bundle():
    lib = BASE.parent / "dsp-lab" / "runtime"
    items = {
        f"runtime/{p.name}": p.read_bytes() for p in lib.iterdir() if ".so" in p.name or p.name == "mix"
    }
    expected = "14ed79fd3eb80234923d158bc44e56ade9fc6bab8bcb95437af4120552aca979"
    if hashlib.sha256(items["runtime/libharman_dsp_prepp.so"]).hexdigest() != expected:
        raise ValueError("Incorrect DSP library")
    if (
        hashlib.sha256(items["runtime/libflex_rendering.so.2"]).hexdigest()
        != "175db43795b277fd054ff5b4a4565f98528b83cbac289085da1d9597de2f683c"
    ):
        raise ValueError("Incorrect renderer")
    items["cuepoints"] = (BASE / "seek-lab/build/cuepoints-aarch64").read_bytes()
    items["remix"] = (BASE / "native-player/build/remix-arm64").read_bytes()
    items["mix"] = (BASE / "player/mix").read_bytes()
    meter = BASE.parent / "post-render/build/runtime"
    items["runtime/libharman_voc.so"] = (meter / "libharman_voc.so").read_bytes()
    if (
        hashlib.sha256(items["runtime/libharman_voc.so"]).hexdigest()
        != "8d6b9cca7d8d567a447f9c95e4d391442d0e10711ed92a5bd7d8a34f529dfa4d"
    ):
        raise ValueError("Incorrect original PureVoice library")
    items["runtime/meter"] = (meter / "meter").read_bytes()
    items["meter"] = (BASE / "player/meter").read_bytes()
    items["immersion.py"] = (BASE / "player/immersion.py").read_bytes()
    items["cast_render.py"] = (BASE / "player/cast_render.py").read_bytes()
    for f in ("cue_index.py", "indexed.py", "immersion_formats.py", "auto_source.py"):
        items[f] = (BASE / "player" / f).read_bytes()
    items["volume.py"] = (BASE / "player/volume.py").read_bytes()
    items["engine.py"] = (BASE / "player/engine.py").read_bytes()
    items["audio.sha256"] = "".join(
        hashlib.sha256(v).hexdigest() + "  " + k + "\n" for k, v in items.items()
    ).encode()
    archive = io.BytesIO()
    with tarfile.open(fileobj=archive, mode="w") as t:
        for k, v in items.items():
            s = tarfile.TarInfo(k)
            s.size = len(v)
            s.mode = (
                0o700
                if k
                in (
                    "mix",
                    "remix",
                    "cuepoints",
                    "meter",
                    "runtime/meter",
                    "runtime/mix",
                    "runtime/ld-linux-armhf.so.3",
                )
                else 0o600
            )
            s.mtime = int(time.time())
            t.addfile(s, io.BytesIO(v))
    return archive.getvalue()


def stage():
    if ugoos.status()["players"]:
        raise RuntimeError("Kodi in use")
    tmp = ROOT + ".stage-" + str(time.time_ns())
    cmd = f"""set -eu; umask 077; mkdir {tmp}; cd {tmp}; tar -xf -; sha256sum -c audio.sha256
./remix -hide_banner -filters 2>/dev/null | grep barpcm
./mix clear 6 </dev/null >/dev/null 2>startup.log
grep 'mode=clear' startup.log
./meter 6 6 1 1 </dev/null 2>meter.log | grep '"frames":0'
python3 -B auto_source.py status | grep -F '"state":"idle"'
python3 -B engine.py status"""
    print(ugoos.run(cmd, bundle(), timeout=40).decode())
    return tmp


def promote(tmp):
    if not re.fullmatch(re.escape(ROOT) + r"\.stage-\d{19}", tmp):
        raise ValueError("Unknown private staging path")
    if ugoos.status()["players"]:
        raise RuntimeError("Kodi in use")
    backup = ROOT + ".previous-" + str(time.time_ns())
    cmd = f"""set -eu; test -d {tmp}; test ! -L {tmp}; test ! -L {ROOT}
cd {tmp}; sha256sum -c audio.sha256 >/dev/null; cd ..
if test -d {ROOT}; then mv {ROOT} {backup}; fi
if ! mv {tmp} {ROOT}; then
    if test -d {backup}; then mv {backup} {ROOT}; fi
    exit 1
fi
cd {ROOT}; sha256sum -c audio.sha256 >/dev/null"""
    ugoos.run(cmd, timeout=20)
    print(status())


if __name__ == "__main__":
    if sys.argv[1:] == ["stage"]:
        print(stage())
    elif len(sys.argv) == 3 and sys.argv[1] == "promote":
        promote(sys.argv[2])
    elif not sys.argv[1:]:
        promote(stage())
    else:
        raise SystemExit("Use stage, promote <path>, or no arguments.")
