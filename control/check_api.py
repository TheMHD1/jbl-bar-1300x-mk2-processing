"""Controller client for local installation checks."""

import urllib.request, json
from pathlib import Path


def request(path="state", payload=None):
    cfg = json.loads((Path(__file__).resolve().parent / "state" / "connection.json").read_text())
    req = urllib.request.Request(
        cfg["url"] + "/api/" + path,
        data=json.dumps(payload).encode() if payload else None,
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + cfg["key"]},
    )
    return json.load(
        urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
            req, timeout=100 if path in ("listen", "immersive") else 45 if path=="tv" else 35
        )
    )


if __name__ == "__main__":
    x = request()
    print(x["eq"], x["rear"], x["smart"], x["pure"], x["device"]["firmware"], x["playback"])
