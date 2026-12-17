"""Create the private local controller pairing card and Kodi connection config."""

import os, secrets, json
from bridge import DATA, KEYFILE, BASE
from pathlib import Path


def make():
    os.umask(0o077)
    if not KEYFILE.exists():
        with KEYFILE.open("x") as f:
            f.write(secrets.token_urlsafe(32))
    key = KEYFILE.read_text().strip()
    if len(key) != 43:
        raise ValueError("Invalid local pairing information")
    link = BASE + "/#key=" + key
    card = DATA / "pairing-card.html"
    card.write_text(
        f"""<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="referrer" content="no-referrer"><title>JBL 1300X • Pair</title><style>body{{margin:0;background:#121212;color:white;font:16px/1.5 system-ui;text-align:center}}main{{margin:5vh auto;width:min(88vw,460px)}}a{{display:block;border-radius:11px;background:#ff6933;color:#111;font-weight:700;padding:14px;text-decoration:none;margin:20px 0}}p{{color:#bdbdbd}}img{{width:min(72vw,275px);border-radius:12px}}code{{overflow-wrap:anywhere}}</style><main><h1>JBL Bar 1300X</h1><a href="{link}">Open sound controls</a><p>Open on the controller host. On the Ugoos, open Kodi → Add-ons → Program add-ons → JBL Bar 1300X.</p><p>Keep this file private. It can change sound settings and restart the current video.</p></main></html>"""
    )
    card.chmod(0o600)
    (DATA / "connection.json").write_text(json.dumps(dict(url=BASE, key=key)))
    (DATA / "connection.json").chmod(0o600)
    print(card)


if __name__ == "__main__":
    make()
