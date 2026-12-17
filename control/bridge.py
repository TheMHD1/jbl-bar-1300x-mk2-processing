"""Local sound control service. No arbitrary remote commands or media URIs are accepted."""

from aiohttp import web
import asyncio, hmac, os, logging
from bar import DATA, ROOT, lock, connect, read, store
from native import apply, decorate, Conflict
import ugoos, playback, immersive
import s95f_copy
from immersive_session import ImmersiveSession
from long_pause import LongPause
from match_scene import recommend
from voice_session import VoiceSession, VOICE_MODES
from listening_auto import Listening

LOCAL = os.environ.get("JBL_CONTROLLER_HOST", "127.0.0.1")
PORT = int(os.environ.get("JBL_CONTROLLER_PORT", "18743"))
BASE = f"http://{LOCAL}:{PORT}"
KEYFILE = DATA / "controller-key"
CLIENTS = frozenset(x for x in (LOCAL, "127.0.0.1", ugoos.HOST) if x)
LIMIT = asyncio.Lock()
_LOG = logging.getLogger("bar")


class Console:
    def __init__(self):
        self.device = None
        self.voice = VoiceSession(LIMIT, lock, self.query, DATA / "voice-session.json")
        self.immersive = ImmersiveSession(
            LIMIT, lock, self.query, DATA / "immersive-session.json", immersive.wait, immersive.check
        )
        self.pause = LongPause(LIMIT, DATA / "long-pause.json")
        self.auto = Listening(self, LIMIT, DATA)

    async def query(self):
        if not self.device:
            self.device = await connect()
        return self.device

    async def state(self, action=None, value=None, revision=None):
        try:
            d = await self.query()
            s = await apply(d, action, value, revision) if action else await read(d)
            if action:
                self.voice.owner_applied_locked(action)
            store("current.json", s)
            result = decorate(s)
            result["voice_warning"] = self.voice.warning
            result["immersive_match"] = self.immersive.status()
            result["long_pause"] = self.pause.status()
            result["auto"] = self.auto.status()
            return result
        except Exception:
            self.device = None
            raise


def mode_status():
    try:
        import playback

        status = playback.status()
        if isinstance(status, dict) and status.get("mode") in playback.MODES:
            return status
    except Exception:
        pass
    return dict(
        available=False,
        mode="unknown",
        reason="Kodi playback is unconfirmed. Refresh before changing modes.",
    )


def check_native_transition(playing):
    if playing.get("mode") not in playback.MODES:
        raise ValueError("Confirm Kodi playback before changing voice processing or soundbar modes.")
    if playing.get("mode") in VOICE_MODES:
        raise ValueError("Choose Original audio before changing voice processing or soundbar modes.")


def match_playback(state, playing):
    # Populate matching fields in the JBL event schema from confirmed Ugoos
    # PCM output. Never transfer Kodi's format to TV or a different input.
    state["playback"] = playing
    state.pop("ugoos_pcm", None)
    stream = state.get("stream") or {}
    pcm = playing.get("pcm") or {}
    confirmed = (
        state.get("input") == "HDMI1"
        and stream.get("source") == "HDMI"
        and stream.get("is_streaming") == "true"
        and stream.get("is_atmos") == "false"
    )
    info = {}
    if confirmed and pcm.get("channels") in (2, 6, 8):
        state["ugoos_pcm"] = pcm
        info = dict(
            source="com.harman.HDMI",
            codec_type="PCM" if pcm["channels"] == 2 else "Multi-Ch. PCM",
            proc_type="",
            channels=pcm["channels"],
            sample_rate=pcm.get("rate"),
        )
    state["matched_mode"] = recommend(state["input"], info, stream.get("is_atmos") != "false")
    return state["matched_mode"]


async def decorate_playback(state, controller):
    if "tv_speakers" in state:
        playing = await asyncio.to_thread(mode_status)
    else:
        playing, state["tv_speakers"] = await asyncio.gather(
            asyncio.to_thread(mode_status), asyncio.to_thread(s95f_copy.status, state)
        )
    match_playback(state, playing)
    controller.auto.tv_disabled = state["tv_speakers"].get("enabled") is False
    state["auto"] = controller.auto.status()
    return web.json_response(state)


async def state(req):
    async with LIMIT:
        with lock():
            controller = req.app[CONTROLLER]
            return await decorate_playback(await controller.state(), controller)


async def auto_status(req):
    return web.json_response(req.app[CONTROLLER].auto.status())


async def immersive_button(controller, body):
    if body.get("action") not in ("start", "end"):
        raise ValueError("Choose Immersive Match or return to the previous EQ.")
    if set(body) - {"action", "revision", "track_token"}:
        raise ValueError("Only the current original soundtrack can be matched.")
    session = controller.immersive
    s = await controller.state()
    if s["revision"] != body["revision"]:
        raise Conflict("The JBL changed. Refresh before continuing.")
    if body["action"] == "end":
        return web.json_response(await session.release_locked())
    session.assert_idle_locked()
    if controller.voice.warning or any(
        (DATA / f).exists()
        for f in ("voice-session.json", "pending-eq.json", "transaction.json", "pending-rear.json")
    ):
        raise Conflict("Finish the previous audio change before starting Immersive Match.")
    token = immersive.valid(body.get("track_token"))
    current = await asyncio.to_thread(mode_status)
    track = current.get("immersive") or {}
    if current["mode"] != "original" or token != track.get("track_token"):
        raise Conflict("The original soundtrack changed. Refresh playback before matching.")
    gains, summary = await asyncio.to_thread(immersive.match, s, track)
    reply = await session.adopt_locked(s, token, gains, summary)
    return web.json_response(reply)


def check_rear_route(mode, speakers):
    online = {r["channel"] for r in speakers if r.get("docked") is False and r.get("status") == "online"}
    if mode == "room-mono" and not online.intersection(("left", "right")):
        raise ValueError("Undock and connect at least one rear for Room mono")
    if mode in ("room-stereo", "rear-clarity", "surround-plus") and not {"left", "right"} <= online:
        raise ValueError("Undock and connect both rears first")


async def button(req):
    if req.content_type != "application/json":
        raise web.HTTPUnsupportedMediaType()
    body = await req.json()
    if not isinstance(body, dict) or type(body.get("revision")) != str:
        raise ValueError("Refresh the bar status first")
    async with LIMIT:
        with lock():
            controller = req.app[CONTROLLER]
            if req.path == "/api/tv":
                if (
                    set(body) != {"enabled", "expected", "revision"}
                    or type(body["enabled"]) is not bool
                    or type(body["expected"]) is not bool
                    or body["enabled"] == body["expected"]
                ):
                    raise ValueError("Choose TV + JBL or JBL only.")
                state_before = await controller.state()
                if state_before["revision"] != body["revision"]:
                    raise Conflict("The JBL changed. Refresh before choosing the TV speakers.")
                tv = await asyncio.to_thread(
                    s95f_copy.set_choice, state_before, body["enabled"], body["expected"]
                )
                result = await controller.state()
                result["tv_speakers"] = tv
                return await decorate_playback(result, controller)
            if req.path == "/api/auto":
                if not (
                    (set(body) == {"revision", "enabled"} and type(body["enabled"]) is bool)
                    or (
                        set(body) == {"revision", "resolution"} and body["resolution"] in ("restore", "keep")
                    )
                ):
                    raise ValueError("Choose Auto on or off.")
                s = await controller.state()
                if s["revision"] != body["revision"]:
                    raise Conflict("The JBL changed. Refresh before choosing Auto.")
                if "resolution" in body:
                    await controller.auto.resolve_locked(body["resolution"])
                else:
                    await controller.auto.set_locked(body["enabled"])
                return await decorate_playback(await controller.state(), controller)
            if req.path == "/api/long-pause":
                if set(body) - {"action", "revision", "id"} or body.get("action") not in ("start", "cancel"):
                    raise ValueError("Choose Long pause or cancel its standby period.")
                if body["action"] == "cancel":
                    return web.json_response(await controller.pause.return_locked(body.get("id")))
                if controller.auto.enabled or controller.auto.hold.pending:
                    raise Conflict("Auto is managing the HDMI hold. Check Auto status first.")
                controller.immersive.assert_idle_locked()
                s = await controller.state()
                if s["revision"] != body["revision"] or s["input"] != "HDMI1":
                    raise Conflict("Check HDMI 1 and refresh the remote before choosing Long pause.")
                if (DATA / "voice-session.json").exists():
                    raise Conflict("Wait for the previous playback session to finish.")
                return web.json_response(await controller.pause.start_locked())
            if req.path == "/api/immersive":
                result = await immersive_button(controller, body)
                await controller.auto.manual_confirmed_locked()
                return result
            controller.immersive.assert_idle_locked()
            if req.path == "/api/listen":
                mode = body.get("mode")
                if type(mode) != str or mode not in playback.MODES:
                    raise ValueError("Unknown playback mode")
                s = await controller.state()
                if s["revision"] != body["revision"]:
                    raise Conflict("Audio settings changed. Refresh before playback.")
                if mode != "original" and (
                    s["input"] != "HDMI1" or not 1 <= s["level"] <= 12 or s["personal"] != "off"
                ):
                    raise ValueError("Use HDMI 1, turn off Personal Listening and choose volume 1 to 12")
                check_rear_route(mode, s["rears"])
                jump = body.get("jump", 0)
                if type(jump) != int or jump not in (-600, -120, -30, 0, 30, 120, 600):
                    raise ValueError("Unsupported skip")
                resume = body.get("resume")
                if not playback.valid_resume(resume, mode, jump):
                    raise ValueError("Invalid stopping point")
                if mode in VOICE_MODES or resume is not None:
                    current = await asyncio.to_thread(mode_status)
                    if not current.get("available"):
                        raise ValueError("Start a compatible video first.")
                    if resume is not None and (
                        current.get("resume_id") != resume or current.get("resume_mode") != mode
                    ):
                        raise Conflict("The stopping point changed. Refresh playback.")
                change = lambda: asyncio.to_thread(playback.switch, mode, max(1, s["level"]), jump, resume)
                result = await controller.voice.listen_locked(mode, s, change, jump=jump)
                if result.get("ok") is True:
                    await controller.auto.manual_confirmed_locked()
                if controller.voice.warning:
                    result["voice_warning"] = controller.voice.warning
                return web.json_response(result)
            if type(body.get("action")) != str:
                raise ValueError("Select a sound control")
            action = body["action"]
            value = body.get("value")
            if action in ("scene", "original", "undo", "personal") or (
                action == "pure" and body.get("value") is True
            ):
                playing = await asyncio.to_thread(mode_status)
                check_native_transition(playing)
            if action == "scene" and value == "match":
                state = await controller.state()
                value = match_playback(state, playing)
                if state["revision"] != body["revision"] or body.get("expected", value) != value:
                    raise Conflict("The input or audio format changed. Refresh to match again.")
            s = await controller.state(body["action"], value, body["revision"])
            await controller.auto.manual_confirmed_locked()
            s["auto"] = controller.auto.status()
            return await decorate_playback(s, controller)


async def home(req):
    return web.Response(text=(ROOT / "web/index.html").read_text(), content_type="text/html")


CONTROLLER = web.AppKey("controller", Console)
ACCESS = web.AppKey("access", str)


@web.middleware
async def private(req, handler):
    try:
        if (
            req.remote not in CLIENTS
            or req.host != f"{LOCAL}:{PORT}"
            or req.headers.get("Origin", BASE) != BASE
        ):
            raise web.HTTPForbidden()
        if req.path.startswith("/api/"):
            if not hmac.compare_digest(
                req.headers.get("Authorization", "").encode(), ("Bearer " + req.app[ACCESS]).encode()
            ):
                raise web.HTTPUnauthorized()
        response = await handler(req)
    except web.HTTPException as err:
        response = web.json_response({"error": err.reason}, status=err.status)
    except Conflict as err:
        response = web.json_response({"error": str(err)}, status=409)
    except BlockingIOError:
        response = web.json_response({"error": "Bar is busy. Retry in a moment."}, status=409)
    except (ValueError, RuntimeError) as err:
        message = str(err)
        if len(message) > 140 or any(x in message for x in ("http", "/", "\\", "\n")):
            message = "Unexpected device reply. Refresh before continuing."
        response = web.json_response({"error": message}, status=422)
    except Exception as err:
        _LOG.warning("Unavailable: %s", type(err).__name__)
        response = web.json_response(
            {"error": "Device unavailable. Check the connection and refresh."}, status=503
        )
    response.headers.update(
        {
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "X-Frame-Options": "DENY",
            "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'",
        }
    )
    return response


async def sessions(application):
    voice = application[CONTROLLER].voice
    match = application[CONTROLLER].immersive
    pause = application[CONTROLLER].pause
    auto = application[CONTROLLER].auto
    await voice.recover()
    await match.recover()
    await pause.recover()
    await auto.start()
    try:
        yield
    finally:
        await auto.close()
        await pause.close()
        await match.close()
        await voice.close()


def app():
    w = web.Application(middlewares=[private], client_max_size=4096)
    w[ACCESS] = KEYFILE.read_text().strip()
    if len(w[ACCESS]) < 35:
        raise ValueError("Pair the local controller first")
    w[CONTROLLER] = Console()
    w.cleanup_ctx.append(sessions)
    w.add_routes(
        [
            web.get("/", home),
            web.get("/api/state", state),
            web.get("/api/auto", auto_status),
            web.post("/api/auto", button),
            web.post("/api/tv", button),
            web.post("/api/apply", button),
            web.post("/api/listen", button),
            web.post("/api/immersive", button),
            web.post("/api/long-pause", button),
        ]
    )
    return w


if __name__ == "__main__":
    os.umask(0o077)
    logging.basicConfig(level=logging.ERROR)
    web.run_app(app(), host=LOCAL, port=PORT, access_log=None, print=None, shutdown_timeout=20)
