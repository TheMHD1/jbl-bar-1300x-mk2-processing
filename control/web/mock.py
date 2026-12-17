"""Loopback-only QA fixture. No imports or write paths from the real controller."""

from pathlib import Path
import json, http.server, threading
import sys

ROOT = Path(__file__).resolve().parent
current = json.loads((ROOT.parent / "state" / "baseline.json").read_text())
current.update(
    revision="offline-v1",
    profiles=dict(
        balanced=[2, -1, -0.5, 0, 1, 0.5, 0],
        music=[2, -0.5, 0, 0, 0, 0.5, 0.5],
        neutral=[0] * 7,
        dialogue=[1, -1, -0.5, 0.5, 1.5, 1, 0],
        detail=[1.5, -0.5, 0, 0, 0.5, 1, 0.5],
        late=[0, -1, -0.5, 0.5, 1, 0, 0],
    ),
    playback={
        "available": True,
        "mode": "original",
        "resume_id": "a" * 24,
        "resume_mode": "cinema-plus",
        "resume_ms": 125000,
    },
    matched_mode="movie",
    video_input=True,
    backup_available=True,
    undo_available=False,
)
current.update(input="HDMI1", immersive_match={"active": False})
current["playback"]["immersive"] = {"label": "DTS:X", "track_token": "c" * 32}
current["long_pause"] = {"active": False, "phase": "off", "id": None}
fixture = set(sys.argv[1:])
if "idle" in fixture:
    current["playback"] = {"available": False, "mode": "original", "idle": True}
elif "pcm" in fixture:
    current["playback"].pop("immersive")
    current["ugoos_pcm"] = {"channels": 6}
if "eq-lock" in fixture:
    current["immersive_match"] = {
        "active": True,
        "summary": {"before": current["eq"]["gains"], "format": "DTS:X"},
    }


def tv_speakers_status(enabled, ready):
    if enabled is None:
        label, detail = "TV speaker status unavailable", "Refresh to check the TV."
    elif not ready:
        label = "TV speakers waiting" if enabled else "JBL only"
        detail = "The TV is unavailable."
    else:
        label, detail = ("TV + JBL" if enabled else "JBL only"), ""
    return {
        "enabled": enabled, "ready": ready, "active": bool(enabled and ready),
        "label": label, "detail": detail,
    }


if fixture & {"tv", "tv-enabled", "tv-unready", "tv-unknown"}:
    enabled = None if "tv-unknown" in fixture else "tv-enabled" in fixture
    current["tv_speakers"] = tv_speakers_status(enabled, enabled is not None and "tv-unready" not in fixture)


def auto_status(enabled, manual=False, needs_resolution=False):
    if not enabled:
        phase, label, detail = "off", "Auto off", "Choose sound settings manually."
    elif current["playback"].get("idle"):
        phase, label, detail = "waiting", "Ready for playback", "Start a title in Kodi."
    elif manual:
        phase, label, detail = "manual", "Manual settings active", "Auto is ready for the next title."
    elif "pcm" in fixture:
        phase, label, detail = "active", "PCM enhanced", "Auto adjusted sound for this title."
    else:
        phase, label, detail = "native", "DTS:X preserved", "The original soundtrack is playing."
    status = {
        "enabled": enabled, "phase": phase, "label": label, "detail": detail,
        "hold": "Managed in Kodi" if enabled else "Manual",
        "tv": current.get("tv_speakers", {}).get("label", "No change"),
    }
    if needs_resolution:
        status.update(hold="Review needed", needs_resolution=True)
    return status


if "legacy" not in fixture:
    current["auto"] = auto_status("auto" in fixture, needs_resolution="recovery" in fixture)


def bump_revision():
    version = int(current["revision"].removeprefix("offline-v"))
    current["revision"] = f"offline-v{version + 1}"


class Mock(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def respond(self, data, mime="application/json", code=200):
        self.send_response(code)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/":
            return self.respond((ROOT / "index.html").read_bytes(), "text/html")
        if self.path == "/api/state":
            return self.respond(json.dumps(current).encode())
        if self.path == "/api/auto":
            if "auto" not in current:
                return self.respond(b"{}", code=404)
            return self.respond(json.dumps(current["auto"]).encode())
        self.respond(b"", code=204)

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        if not 1 < n <= 4096:
            return self.respond(b"{}", code=400)
        a = json.loads(self.rfile.read(n))
        if self.path == "/api/tv":
            speakers = current.get("tv_speakers")
            if speakers is None:
                return self.respond(b"{}", code=404)
            if (
                not isinstance(a, dict) or set(a) != {"enabled", "expected", "revision"}
                or type(a["enabled"]) is not bool or type(a["expected"]) is not bool
                or a["enabled"] == a["expected"]
            ):
                return self.respond(b'{"error":"Choose a speaker output."}', code=400)
            if a["revision"] != current["revision"] or a["expected"] is not speakers["enabled"]:
                return self.respond(b'{"error":"Status changed. Refresh to try again."}', code=409)
            if a["enabled"] and not speakers["ready"]:
                return self.respond(b'{"error":"The TV is unavailable."}', code=409)
            current["tv_speakers"] = tv_speakers_status(a["enabled"], speakers["ready"])
            if "auto" in current:
                current["auto"]["tv"] = current["tv_speakers"]["label"]
            bump_revision()
            return self.respond(json.dumps(current).encode())
        if self.path == "/api/auto":
            if "auto" not in current:
                return self.respond(b"{}", code=404)
            if not isinstance(a, dict) or set(a) not in ({"enabled", "revision"}, {"resolution", "revision"}):
                return self.respond(b'{"error":"Choose an Auto setting."}', code=400)
            if a["revision"] != current["revision"]:
                return self.respond(b'{"error":"Status changed. Refresh to try again."}', code=409)
            auto = current["auto"]
            if "resolution" in a:
                if a["resolution"] not in ("keep", "restore"):
                    return self.respond(b'{"error":"Choose how to resolve HDMI hold."}', code=400)
                if auto["enabled"] or not auto.get("needs_resolution"):
                    return self.respond(b'{"error":"HDMI hold is not ready for resolution."}', code=409)
                current["auto"] = auto_status(False)
                current["auto"]["hold"] = "10-minute timeout" if a["resolution"] == "restore" else "Current Kodi setting"
            elif type(a["enabled"]) is bool:
                current["auto"] = auto_status(
                    a["enabled"], manual=current["immersive_match"]["active"],
                    needs_resolution=auto.get("needs_resolution", False),
                )
            else:
                return self.respond(b'{"error":"Choose an Auto setting."}', code=400)
            bump_revision()
            return self.respond(json.dumps(current).encode())
        if self.path == "/api/long-pause":
            if (
                a.get("action") == "start"
                and not current["long_pause"]["active"]
                and current["playback"].get("idle")
            ):
                current["long_pause"] = {"active": True, "phase": "waiting", "id": "d" * 24}
            elif a.get("action") == "cancel" and a.get("id") == "d" * 24 and current["long_pause"]["active"]:
                current["long_pause"] = {"active": False, "phase": "off", "id": None}
            else:
                return self.respond(b'{"error":"Wrong session."}', code=409)
            return self.respond(json.dumps(current["long_pause"]).encode())
        if self.path == "/api/immersive":
            if (
                a.get("action") == "start"
                and a.get("track_token") == "c" * 32
                and not current["immersive_match"]["active"]
            ):
                current["immersive_match"] = {
                    "active": True,
                    "summary": {"before": current["eq"]["gains"], "format": "DTS:X"},
                }
                current["eq"]["gains"] = [3, 0, 0.5, 1, 1, 1, 0.5]
            elif a.get("action") == "end" and current["immersive_match"]["active"]:
                current["eq"]["gains"] = current["immersive_match"]["summary"]["before"]
                current["immersive_match"] = {"active": False}
            else:
                return self.respond(b'{"error":"Stale selection."}', code=409)
            return self.respond(json.dumps(dict(current["immersive_match"], ok=True)).encode())
        print(self.path, a.get("action"), a.get("value"), a.get("mode"), a.get("jump"), flush=True)
        if a.get("mode") == "night-cinema":
            return self.respond(b'{"error":"Simulated source change. Refresh."}', code=409)
        if self.path == "/api/listen":
            if "resume" in a and (a["resume"] != "a" * 24 or a["mode"] != "cinema-plus"):
                return self.respond(b'{"error":"Wrong stopping point."}', code=409)
            current["playback"]["mode"] = a.get("mode", "original")
            return self.respond(b'{"ok":true,"message":"Mode accepted."}')
        if a.get("action") == "scene":
            current["eq"]["gains"] = current["profiles"].get(a.get("value"), current["profiles"]["balanced"])
            current["undo_available"] = True
        if a.get("action") == "original":
            current["eq"]["gains"] = [3] + [0] * 6
            current["undo_available"] = False
        if self.path == "/api/apply" and current.get("auto", {}).get("enabled"):
            current["auto"] = auto_status(
                True, manual=True, needs_resolution=current["auto"].get("needs_resolution", False),
            )
        self.respond(json.dumps(current).encode())


if __name__ == "__main__":
    with http.server.HTTPServer(("127.0.0.1", 0), Mock) as h:
        print(h.server_port, flush=True)
        stop = threading.Timer(550, h.shutdown)
        stop.daemon = True
        stop.start()
        h.serve_forever()
