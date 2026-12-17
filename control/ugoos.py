"""Use Kodi's local JSON-RPC via an SSH connection to the Ugoos player host."""

from pathlib import Path
import json, os, subprocess, shlex

HOST = os.environ.get("UGOOS_HOST", "")
USER = os.environ.get("UGOOS_USER", "root")
SSH_PORT = os.environ.get("UGOOS_PORT", "22")
REMOTE = os.environ.get("UGOOS_REMOTE", "/storage/videos/jbl-runtime")


def ssh_args():
    if not HOST:
        raise RuntimeError("Set UGOOS_HOST to the Ugoos player address")
    return [
        "ssh",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        "BatchMode=yes",
        "-o",
        "ConnectTimeout=4",
        "-p",
        str(SSH_PORT),
        USER + "@" + HOST,
    ]


def run(script, stdin=None, timeout=12):
    return subprocess.run(
        ssh_args() + [script], input=stdin, stdout=subprocess.PIPE, check=True, timeout=timeout
    ).stdout


KODI_RPC = """import json,socket,sys,time
requests=json.load(sys.stdin)
results=[]
decoder=json.JSONDecoder()
for req in requests:
 with socket.create_connection(('127.0.0.1',9090),timeout=4) as s:
  s.sendall(json.dumps(req).encode())
  buf=b''
  until=time.monotonic()+4
  received=0
  reply=None
  while received<1048576 and time.monotonic()<until and reply is None:
   s.settimeout(max(.01,until-time.monotonic()))
   chunk=s.recv(65536)
   if not chunk:raise RuntimeError('Kodi disconnected')
   received+=len(chunk)
   buf+=chunk
   try:text=buf.decode('utf-8')
   except UnicodeDecodeError:continue
   # A track change can send a Player notification and the RPC reply together.
   while text.strip():
    text=text.lstrip()
    try:r,end=decoder.raw_decode(text)
    except ValueError:break
    if isinstance(r,dict) and r.get('id')==req['id'] and ('result' in r or 'error' in r):
     reply=r
     break
    text=text[end:]
   buf=text.encode('utf-8')
  if reply is None:raise RuntimeError('No matching Kodi reply')
  results.append(reply)
print(json.dumps(results))
"""


def call(*pairs):
    inputs = [dict(jsonrpc="2.0", id=i, method=m, params=p) for i, (m, p) in enumerate(pairs)]
    res = json.loads(run("python3 -c " + shlex.quote(KODI_RPC), json.dumps(inputs).encode()))
    if len(res) != len(inputs):
        raise ValueError("Incomplete Kodi response")
    for r in res:
        if "error" in r:
            raise RuntimeError(r["error"]["message"])
    return [r["result"] for r in res]


def status():
    active, info, gui = call(
        ("Player.GetActivePlayers", {}),
        ("Application.GetProperties", {"properties": ["volume", "muted", "version"]}),
        ("GUI.GetProperties", {"properties": ["currentwindow"]}),
    )
    out = {
        "players": active,
        "volume": info["volume"],
        "muted": info["muted"],
        "window": gui["currentwindow"].get("label"),
        "version": info["version"]["major"],
    }
    for pl in active:
        if pl["type"] != "video":
            continue
        props, item = call(
            (
                "Player.GetProperties",
                {"playerid": pl["playerid"], "properties": ["time", "speed", "currentaudiostream"]},
            ),
            ("Player.GetItem", {"playerid": pl["playerid"], "properties": ["file"]}),
        )
        out.update({k: v for k, v in props.items() if k != "currentaudiostream"})
        out["audio"] = {
            k: v
            for k, v in props["currentaudiostream"].items()
            if k in ["index", "codec", "channels", "samplerate", "bitrate"]
        }
        file = item["item"].get("file", "")
        out["test"] = Path(file).name if file.startswith(REMOTE + "/") else None
    return out


if __name__ == "__main__":
    print(json.dumps(status(), indent=2))

CLIPS = {
    "Check.mkv",
    "Room.mkv",
    "Clear.mkv",
    "SideBack.mkv",
    "Resume.mkv",
    "A-B.mkv",
    "Focus.mkv",
    "Layout.mkv",
}


def stage(src):
    import hashlib

    src = Path(src)
    if src.name not in CLIPS:
        raise ValueError("Unknown clip")
    dest = REMOTE + "/" + src.name
    data = src.read_bytes()
    expected = hashlib.sha256(data).hexdigest()
    response = run(
        f"umask 077; mkdir -p {REMOTE} && test ! -L {REMOTE} && test ! -L {dest} && cat >{dest} && sha256sum {dest}",
        data,
        timeout=45,
    )
    if response.split()[0].decode() != expected:
        raise ValueError("Transfer check failed")
    return expected


def play(name):
    if name not in CLIPS:
        raise ValueError("Unknown clip")
    current = status()
    if current["players"] or current["window"] not in ("Home", "Screensaver"):
        raise RuntimeError("Kodi in use")
    return call(("Player.Open", {"item": {"file": REMOTE + "/" + name}, "options": {"resume": False}}))


def hw():
    return (
        run(
            """for f in /proc/asound/card0/pcm*p/sub0/hw_params;do if ! grep -q closed "$f"; then echo "$f";grep -E '^(format|channels|rate):' "$f"; fi; done; cat /sys/class/display/mode"""
        )
        .decode()
        .strip()
    )
