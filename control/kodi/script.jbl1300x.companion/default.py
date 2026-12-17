import json
import math
import re
import sys
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

import xbmcaddon
import xbmcgui
import xbmcvfs

ADDON_ID = "script.jbl1300x.companion"
TITLE = "JBL Bar 1300X"
CONNECTION = f"special://profile/addon_data/{ADDON_ID}/connection.json"
SELFTEST_MARKER = "special://temp/jbl1300x-selftest.txt"
RESPONSE_LIMIT = 64 * 1024
PROFILES = (
    ("balanced", "Balanced"),
    ("dialogue", "Dialogue"),
    ("music", "Music"),
    ("late", "Late night"),
    ("neutral", "Neutral"),
    ("detail", "Detail"),
    ("my_mix", "My mix"),
)
REAR_LEVELS = {1: "Low", 2: "Mid", 3: "High"}
LISTENING_MODES = (("pure", "Pure"), ("smart", "Smart"), ("personal", "Personal"))
PLAY_MODES = (
    ("surround-plus", "Surround Plus", "PureVoice 2.0 + SmartDetails + Flex with separate rear clarity detection"),
    ("cinema-plus", "Cinema Plus", "JBL PureVoice 2.0 + SmartDetails + Flex Wide"),
    ("rear-clarity", "Rear Clarity", "SmartDetails clarity for quiet surrounds and rear detail"),
    ("night-cinema", "Night Cinema", "PureVoice 2.0 + SmartDetails with linked loudness reduction"),
    ("wide", "Flex Wide", "MK2 Flex renderer virtual width (MultiBeam 3.0 is hardware-only)"),
    ("clear", "PureVoice 2.0 + SmartDetails", "JBL dialogue optimization + detail/clarity lift"),
    ("voice", "MK2 PureVoice 2.0", "JBL center-channel dialogue optimization"),
    ("details", "SmartDetails", "JBL MK2 detail/clarity lift (AudioSense)"),
    ("bass-focus", "Bass Focus", "Reduce low-mid buildup without increasing subwoofer drive"),
    ("room-mono", "Room mono", "Full mix for a single detached rear or the pair, plus front sound"),
    ("room-stereo", "Room stereo", "Send a left and right mix to the rears and keep the front playing"),
    ("original", "Original audio", "Restore the chosen soundtrack, normal seeking and object audio"),
)
SKIPS = (
    (-600, "Back 10 minutes"),
    (-120, "Back 2 minutes"),
    (-30, "Back 30 seconds"),
    (30, "Forward 30 seconds"),
    (120, "Forward 2 minutes"),
    (600, "Forward 10 minutes"),
)
ON = (True, "1", "on", "true")
OFF = (False, "0", "off", "false")
EQ_STEPS = [step / 2 for step in range(-6, 7)]


class RemoteError(Exception):
    """A connection or controller error safe to show in Kodi."""


class RejectRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def field(state, key):
    value = state.get(key)
    return value if isinstance(value, dict) else {}


def toggle_label(value):
    if value in ON:
        return "On"
    if value in OFF:
        return "Off"
    return "Unavailable"


def speaker_output(enabled):
    return "TV + JBL" if enabled else "JBL only"


def display(value, fallback="Unavailable"):
    if type(value) not in (str, int, float) or value == "":
        return fallback
    return re.sub(r"[\x00-\x1f\x7f\[\]]", " ", str(value))[:160].strip() or fallback


def gain_label(gain):
    return f"{gain:+g} dB" if gain else "0 dB"


def frequency_label(freq):
    if freq >= 1000:
        return f"{freq / 1000:g} kHz"
    return f"{freq:g} Hz"


def numbers(values):
    return (
        isinstance(values, list)
        and len(values) == 7
        and all(type(value) in (int, float) and math.isfinite(value) for value in values)
    )


class Controller:
    def __init__(self):
        path = Path(xbmcvfs.translatePath(CONNECTION))
        try:
            config = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise RemoteError("The Kodi connection file is missing or unreadable.") from None

        if (
            not isinstance(config, dict)
            or not isinstance(config.get("url"), str)
            or not re.fullmatch(r"http://[A-Za-z0-9.:\[\]-]+:\d{1,5}/?", config["url"])
        ):
            raise RemoteError("The Kodi connection file has an invalid controller address.")
        key = config.get("key")
        if not isinstance(key, str) or not re.fullmatch(r"[!-~]{1,1024}", key):
            raise RemoteError("The Kodi connection file has an invalid access key.")

        self.key = key
        self.url = config["url"].rstrip("/")
        self.opener = build_opener(ProxyHandler({}), RejectRedirects())

    def fetch(self, path, body=None, timeout=10):
        data = None if body is None else json.dumps(body).encode("utf-8")
        request = Request(
            self.url + path,
            data=data,
            headers={"Accept": "application/json", "Authorization": f"Bearer {self.key}"},
        )
        if data is not None:
            request.add_header("Content-Type", "application/json")

        try:
            with self.opener.open(request, timeout=timeout) as response:
                result = self.read_json(response)
        except HTTPError as error:
            with error:
                if error.code in (401, 403):
                    raise RemoteError("The controller denied access.") from None
                try:
                    result = self.read_json(error)
                except (RemoteError, OSError, HTTPException):
                    raise RemoteError("The controller rejected the request.") from None
            self.check_error(result)
            raise RemoteError("The controller rejected the request.") from None
        except (URLError, OSError, HTTPException):
            raise RemoteError("The controller timed out or could not be reached.") from None

        self.check_error(result)
        return result

    @staticmethod
    def read_json(response):
        raw = response.read(RESPONSE_LIMIT + 1)
        if len(raw) > RESPONSE_LIMIT:
            raise RemoteError("The controller sent an oversized response.")
        try:
            result = json.loads(raw)
        except ValueError:
            raise RemoteError("The controller sent an unreadable response.") from None
        if not isinstance(result, dict):
            raise RemoteError("The controller sent an unexpected response.")
        return result

    def check_error(self, result):
        if "error" in result:
            message = result["error"]
            if isinstance(message, str):
                message = message.replace(self.key, "[redacted]")
            raise RemoteError(display(message, "The controller rejected the request."))

    @staticmethod
    def check_state(result):
        firmware = field(result, "device").get("firmware")
        revision = result.get("revision")
        if not isinstance(firmware, str) or not firmware or not isinstance(revision, str) or not revision:
            raise RemoteError("The controller did not return complete soundbar status.")
        return result

    def state(self):
        return self.check_state(self.fetch("/api/state"))

    def set_auto(self, enabled, revision):
        payload = {"enabled": enabled, "revision": revision}
        result = self.check_state(self.fetch("/api/auto", payload, timeout=35))
        if field(result, "auto").get("enabled") is not enabled:
            raise RemoteError("The controller did not confirm Auto.")
        return result

    def resolve_auto_hold(self, resolution, revision):
        payload = {"resolution": resolution, "revision": revision}
        result = self.check_state(self.fetch("/api/auto", payload, timeout=35))
        if field(result, "auto").get("enabled") is not False:
            raise RemoteError("The controller did not confirm that Auto is off.")
        return result

    def set_tv_speakers(self, enabled, expected, revision):
        payload = {"enabled": enabled, "expected": expected, "revision": revision}
        result = self.check_state(self.fetch("/api/tv", payload, timeout=45))
        if field(result, "tv_speakers").get("enabled") is not enabled:
            raise RemoteError("The controller did not confirm the speaker output.")
        return result

    def apply(self, action, value, revision, expected=None):
        payload = {"action": action, "value": value, "revision": revision}
        if expected is not None:
            payload["expected"] = expected
        return self.check_state(self.fetch("/api/apply", payload, timeout=35))

    def listen(self, mode, revision, jump=0, resume=None):
        body = {"mode": mode, "revision": revision, "jump": jump}
        if resume is not None:
            body["resume"] = resume
        result = self.fetch("/api/listen", body, timeout=100)
        if result.get("ok") is not True:
            raise RemoteError("The controller could not confirm playback.")
        if result.get("voice_warning"):
            raise RemoteError(result["voice_warning"])

    def immersive(self, revision, token=None):
        payload = {"action": "end" if token is None else "start", "revision": revision}
        if token is not None:
            payload["track_token"] = token
        reply = self.fetch("/api/immersive", payload, timeout=100)
        if reply.get("ok") is not True or reply.get("warning"):
            raise RemoteError(display(reply.get("warning"), "Could not verify the JBL equalizer."))
        return reply

    def long_pause(self, revision, current=None):
        body = {"action": "cancel" if current else "start", "revision": revision}
        if current:
            body["id"] = current
        reply = self.fetch("/api/long-pause", body, timeout=40)
        if reply.get("warning") or reply.get("active") is not (current is None):
            raise RemoteError(display(reply.get("warning"), "Check Keep audio device alive in Kodi."))
        return reply


class Remote:
    def __init__(self, controller, state, dialog):
        self.controller = controller
        self.state = state
        self.dialog = dialog
        self.icon = xbmcaddon.Addon(ADDON_ID).getAddonInfo("icon")

    def choose(self, heading, rows, selected=0):
        entries = []
        for title, detail in rows:
            entry = xbmcgui.ListItem(label=title, label2=detail)
            entries.append(entry)
        return self.dialog.select(heading, entries, preselect=selected, useDetails=True)

    def notify(self, text):
        self.dialog.notification(TITLE, text, self.icon, 2500, False)

    def refresh(self, announce=False):
        try:
            self.state = self.controller.state()
        except RemoteError as error:
            if announce:
                self.dialog.ok(TITLE, str(error))
            return False
        if announce:
            self.notify("Status refreshed")
        return True

    def toggle_auto(self):
        auto = field(self.state, "auto")
        enabled = auto.get("enabled")
        if type(enabled) is not bool:
            self.dialog.ok(TITLE, "This controller did not report Auto. Manual controls are available.")
            return
        if auto.get("needs_resolution") is True:
            if not enabled:
                self.resolve_auto_hold()
                return
            if not self.dialog.yesno("HDMI hold", "Turn Auto off to resolve the unconfirmed Kodi HDMI hold change?"):
                return
        try:
            self.state = self.controller.set_auto(not enabled, self.state["revision"])
        except RemoteError as error:
            self.refresh()
            self.dialog.ok(TITLE, str(error))
            return
        self.notify("Auto off" if enabled else "Auto on")

    def resolve_auto_hold(self):
        choice = self.choose(
            "Resolve HDMI hold",
            [
                ("Keep Kodi setting", "Use the current Kodi HDMI keepalive setting"),
                ("Restore 10 minutes", "Return to the previous HDMI timeout when Kodi is idle"),
            ],
        )
        if choice < 0:
            return
        try:
            self.state = self.controller.resolve_auto_hold(("keep", "restore")[choice], self.state["revision"])
        except RemoteError as error:
            self.refresh()
            self.dialog.ok(TITLE, str(error))
            return
        auto = field(self.state, "auto")
        status = display(auto.get("hold"), "Check the HDMI hold status in Kodi.")
        if auto.get("needs_resolution") is True:
            self.dialog.ok("HDMI hold", status)
        else:
            self.notify(status)

    def toggle_tv_speakers(self):
        tv = field(self.state, "tv_speakers")
        enabled = tv.get("enabled")
        if type(enabled) is not bool or (not enabled and tv.get("ready") is not True):
            self.dialog.ok("Speaker output", display(tv.get("detail"), "TV speakers are unavailable."))
            return
        output = speaker_output(not enabled)
        if not self.dialog.yesno("Speaker output", f"Use {output} until you change this setting?"):
            return
        try:
            self.state = self.controller.set_tv_speakers(not enabled, enabled, self.state["revision"])
        except RemoteError as error:
            self.refresh()
            self.dialog.ok(TITLE, str(error))
            return
        self.notify(f"{output} selected")

    def apply(self, action, value=None):
        try:
            expected = self.state.get("matched_mode") if action == "scene" and value == "match" else None
            self.state = self.controller.apply(action, value, self.state["revision"], expected)
        except RemoteError as error:
            if not self.refresh():
                self.dialog.ok(TITLE, f"{error}\nRefresh status before trying again.")
            else:
                self.dialog.ok(TITLE, str(error))
            return False
        if action == "original" and self.state.get("rear_restore_pending"):
            self.dialog.ok(
                TITLE,
                "EQ and listening modes restored. Undock both rears and restore again to set their saved level.",
            )
        else:
            self.notify("Soundbar updated")
        return True

    def current_profile(self):
        equalizer = field(self.state, "eq")
        if str(equalizer.get("active")) != "0":
            return "Soundbar preset"
        gains = equalizer.get("gains")
        profiles = field(self.state, "profiles")
        for name, label in PROFILES:
            if numbers(profiles.get(name)) and gains == profiles[name]:
                return label
        return "Custom EQ"

    def show_profiles(self):
        available = field(self.state, "profiles")
        options = [(key, label) for key, label in PROFILES if numbers(available.get(key))]
        equalizer = field(self.state, "eq")
        gains = equalizer.get("gains")
        custom = str(equalizer.get("active")) == "0"
        rows = [
            (label, "Current curve" if custom and available[key] == gains else "") for key, label in options
        ]
        if numbers(gains):
            rows.append(("Save current EQ as My mix", "Keep this curve for later"))
        if not rows:
            self.dialog.ok("Sound profiles", "The controller has no profiles available.")
            return
        choice = self.choose("Sound profiles", rows)
        if 0 <= choice < len(options):
            self.apply("profile", options[choice][0])
        elif choice == len(options) and self.dialog.yesno(
            "Save My mix", "Save the current EQ as My mix? This replaces any previously saved My mix."
        ):
            self.apply("save_mix")

    def edit_eq(self):
        equalizer = field(self.state, "eq")
        gains = equalizer.get("gains")
        frequencies = equalizer.get("frequencies")
        if not numbers(gains) or not numbers(frequencies):
            self.dialog.ok("Equalizer", "The controller did not report all seven EQ bands.")
            return

        draft = gains.copy()
        labels = [frequency_label(freq) for freq in frequencies]
        selected = 0
        while True:
            rows = [(label, gain_label(gain)) for label, gain in zip(labels, draft)]
            rows.append(("Apply equalizer", "Apply all seven bands to the soundbar"))
            selected = self.choose("Equalizer", rows, selected)
            if selected < 0:
                return
            if selected == len(draft):
                if draft == gains and str(equalizer.get("active")) == "0":
                    return
                if any(gain not in EQ_STEPS for gain in draft):
                    self.dialog.ok("Equalizer", "Set all bands between -3 and +3 dB in half-decibel steps.")
                    continue
                self.apply("eq", draft)
                return

            choices = [(gain_label(gain), "") for gain in EQ_STEPS]
            current = min(range(len(EQ_STEPS)), key=lambda step: abs(EQ_STEPS[step] - draft[selected]))
            choice = self.choose(labels[selected], choices, current)
            if choice >= 0:
                draft[selected] = EQ_STEPS[choice]

    def rear_text(self, channel):
        rears = self.state.get("rears")
        if not isinstance(rears, list):
            return "Unavailable"
        for rear in rears:
            if not isinstance(rear, dict) or rear.get("channel") != channel:
                continue
            status = "Docked" if rear.get("docked") is True else display(rear.get("status")).capitalize()
            battery = rear.get("battery")
            if type(battery) in (int, float) and 0 <= battery <= 100:
                status += f" · {battery:g}%"
            if rear.get("charging") is True:
                status += " · Charging"
            return status
        return "Unavailable"

    def rear_level(self):
        return display(field(self.state, "rear").get("volume"))

    def adjust_rears(self):
        level = self.rear_level()
        rows = [
            (label, "Current level" if str(value) == level else "") for value, label in REAR_LEVELS.items()
        ]
        selected = int(level) - 1 if level in ("1", "2", "3") else 0
        choice = self.choose("Rear speaker level", rows, selected)
        if choice >= 0 and str(choice + 1) != level:
            self.apply("rear", choice + 1)

    def show_scenes(self):
        wired = self.state.get("video_input", False)
        matched = "Music" if self.state.get("matched_mode") == "music" or not wired else "Movie"
        options = [
            ("match", "Match current input", f"Apply {matched} now. No background switching."),
            ("movie", "Movie", "Balanced EQ, Smart and PureVoice on. Both connected rears to High."),
            (
                "music",
                "Music",
                "Music EQ with Smart and PureVoice off"
                if wired
                else "Music EQ for the current audio source",
            ),
            (
                "standard",
                "Standard",
                "Flat EQ with Smart and PureVoice off" if wired else "Flat EQ for the current audio source",
            ),
        ]
        if not wired:
            options = [o for o in options if o[0] != "movie"]
        choice = self.choose("Soundbar modes", [(name, description) for _, name, description in options])
        if choice >= 0:
            key, name, description = options[choice]
            if key == "match":
                description = next(detail for _, title, detail in options if title == matched)
            if self.dialog.yesno(name, description + "  Apply to the JBL?"):
                self.apply("scene", key)

    def show_modes(self):
        selected = 0
        while True:
            rows = [(label, toggle_label(self.state.get(key))) for key, label in LISTENING_MODES]
            selected = self.choose("Listening modes", rows, selected)
            if selected < 0:
                return
            key, label = LISTENING_MODES[selected]
            current = toggle_label(self.state.get(key))
            if current == "Unavailable":
                self.dialog.ok(label, "The controller did not report this mode's current state.")
                continue
            choice = self.choose(label + " mode", [("Off", ""), ("On", "")], int(current == "On"))
            if choice >= 0 and bool(choice) != (current == "On"):
                self.apply(key, bool(choice))

    def show_status(self):
        height = field(self.state, "height")
        stream = field(self.state, "stream")
        device = field(self.state, "device")
        status = [
            f"Input  {display(self.state.get('input'))}",
            f"Dolby Atmos stream  {toggle_label(stream.get('is_atmos'))}",
            f"Height setting  {REAR_LEVELS.get(int(height['atmos_level']), 'Unknown') if str(height.get('atmos_level')) in ('1', '2', '3') else 'Unknown'}",
            f"Left rear  {self.rear_text('left')}",
            f"Right rear  {self.rear_text('right')}",
            f"Firmware  {display(device.get('firmware'))}",
        ]
        pcm = field(self.state, "ugoos_pcm")
        if pcm:
            status.insert(
                1, f"Ugoos PCM  {display(pcm.get('channels'))} channels · {display(pcm.get('rate'))} Hz"
            )
        track = self.immersive_track()
        if track:
            status.insert(1, "Kodi passthrough  " + display(track.get("label")))
        if field(self.state, "immersive_match").get("active"):
            status.insert(1, "Immersive Match  •  Temporary EQ")
        auto = field(self.state, "auto")
        enabled = auto.get("enabled")
        if enabled is not True and field(self.state, "long_pause").get("active"):
            status.insert(1, "Long pause  •  Return to 10 minutes after playback")
        if type(enabled) is bool:
            headline = "Auto  •  " + ("On" if enabled else "Off")
            label = display(auto.get("label"), "")
            status.append(f"{headline}  •  {label}" if label else headline)
            for title, key in (("", "detail"), ("HDMI hold  •  ", "hold"), ("TV  •  ", "tv")):
                text = display(auto.get(key), "")
                if text and text != label:
                    status.append(title + text)
        tv = field(self.state, "tv_speakers")
        if tv:
            enabled = tv.get("enabled")
            output = speaker_output(enabled) if type(enabled) is bool else "Unavailable"
            status.append(f"Speaker output  •  {output}")
            label = display(tv.get("label"), "")
            detail = display(tv.get("detail"), "")
            if label and label != output:
                status.append(label)
            if detail and detail not in (label, output):
                status.append(detail)
        self.dialog.ok("Soundbar status", "\n".join(status))

    def long_pause(self):
        hold = field(self.state, "long_pause")
        active = hold.get("active") is True
        if active and not hold.get("id"):
            self.dialog.ok(TITLE, "Check Keep audio device alive in Kodi.")
            return False
        message = (
            "Restore the ten-minute HDMI timeout now?"
            if active
            else "Keep HDMI audio open through long pauses? Start a movie within ten minutes. This may occupy the audio output until Stop. The ten-minute setting then returns."
        )
        if not self.dialog.yesno("Long pause", message):
            return False
        try:
            self.controller.long_pause(self.state["revision"], hold["id"] if active else None)
        except RemoteError as error:
            self.refresh()
            self.dialog.ok(TITLE, str(error))
            return False
        self.notify("Ten-minute timeout restored" if active else "Long pause ready  •  Start your movie")
        return True

    def immersive_track(self):
        playing = field(self.state, "playback")
        if playing.get("mode") != "original" or self.state.get("input") != "HDMI1":
            return {}
        track = field(playing, "immersive")
        if not re.fullmatch("[a-f0-9]{32}", str(track.get("track_token", ""))):
            return {}
        return track

    def immersive(self):
        active = field(self.state, "immersive_match").get("active") is True
        token = None if active else self.immersive_track().get("track_token")
        if not active and not token:
            return False
        message = (
            "Restore the previous JBL EQ and keep the original track playing?"
            if active
            else "Keep the original soundtrack playing? The Ugoos compares this passage with MK2 processing. "
            "The JBL applies a temporary EQ until Stop or a track change."
        )
        if not self.dialog.yesno("End Immersive Match" if active else "Immersive Match", message):
            return False
        self.notify("Restoring EQ…" if active else "Analyzing soundtrack…")
        try:
            reply = self.controller.immersive(self.state["revision"], token)
        except RemoteError as error:
            self.refresh()
            self.dialog.ok(TITLE, str(error))
            return False
        if active:
            self.notify("Previous EQ restored")
        elif reply.get("active"):
            self.notify("Immersive Match  •  Original audio")
        elif field(reply, "summary").get("result") == "insufficient_signal":
            self.notify("Too little sound to match. Try another scene.")
        else:
            self.notify("EQ already close. Settings unchanged.")
        return True

    def start_mode(self, mode, jump=0, resume=None):
        try:
            self.controller.listen(mode, self.state["revision"], jump, resume)
        except RemoteError as error:
            self.refresh()
            self.dialog.ok(TITLE, str(error))
            return False
        return True

    def play(self, resume=False):
        current = field(self.state, "playback").get("mode")
        auto_enabled = field(self.state, "auto").get("enabled") is True
        heading = "Playback override" if auto_enabled else "Play enhanced"
        point = field(self.state, "playback") if resume else {}
        if resume:
            choice = next((i for i, row in enumerate(PLAY_MODES) if row[0] == point.get("resume_mode")), -1)
        else:
            options = [
                (label, ("Playing  •  " if mode == current else "") + detail)
                for mode, label, detail in PLAY_MODES
            ]
            if self.immersive_track():
                options.insert(0, ("Immersive Match", "Keep the original format with temporary JBL EQ"))
            choice = self.choose(heading, options)
            if self.immersive_track() and choice >= 0:
                if choice == 0:
                    return self.immersive()
                choice -= 1
        if choice < 0:
            return False
        mode, label, _ = PLAY_MODES[choice]
        if current == mode and not auto_enabled:
            return True
        prompt = (
            "Return to the original track and normal seeking?"
            if mode == "original"
            else f"Play {label} with channel-based sound? Indexed MKV videos support seeking. Original audio restores Atmos or DTS:X."
        )
        if resume:
            prompt = f"Continue {label} from your last stop with the selected track and captions? Original audio restores Atmos or DTS:X."
        if auto_enabled:
            prompt += " Your choice takes priority for this title."
        if (
            mode in ("voice", "clear", "cinema-plus", "surround-plus", "night-cinema")
            and toggle_label(self.state.get("pure")) == "On"
        ):
            prompt += (
                " The bar’s PureVoice will switch off temporarily so speech runs through one processor."
            )
        if not self.dialog.yesno(heading, prompt):
            return False
        return self.start_mode(mode, resume=point.get("resume_id"))

    def skip(self):
        current = field(self.state, "playback")
        choice = self.choose("Skip", [(label, "Jump to a nearby keyframe") for _, label in SKIPS], 3)
        if choice < 0:
            return False
        return self.start_mode(current["mode"], SKIPS[choice][0])

    def undo(self):
        if self.dialog.yesno(
            "Undo last change", "Undo the most recent soundbar change made with the controller?"
        ):
            self.apply("undo")

    def restore(self):
        if self.dialog.yesno(
            "Restore original settings", "Apply the soundbar settings saved in the original backup?"
        ):
            self.apply("original")

    def show(self):
        if self.state.get("voice_warning"):
            self.dialog.ok(TITLE, display(self.state["voice_warning"]))
        match = field(self.state, "immersive_match")
        if match.get("warning"):
            self.dialog.ok(TITLE, display(match["warning"]))
        auto = field(self.state, "auto")
        if auto.get("enabled") is not True and field(self.state, "long_pause").get("warning"):
            self.dialog.ok(TITLE, display(self.state["long_pause"]["warning"]))
        selected_key = "play" if field(self.state, "playback").get("available") else "scenes"
        if match.get("active") or self.immersive_track():
            selected_key = "immersive"
        if type(auto.get("enabled")) is bool:
            selected_key = "auto"
        while True:
            auto = field(self.state, "auto")
            auto_enabled = auto.get("enabled") is True
            rear_level = self.rear_level()
            rear_detail = REAR_LEVELS[int(rear_level)] if rear_level in ("1", "2", "3") else "Unavailable"
            options = [
                (
                    "scenes",
                    "Soundbar modes",
                    "Movie, Music, Standard or match the current input",
                    self.show_scenes,
                ),
                ("profiles", "EQ profiles", self.current_profile(), self.show_profiles),
                ("eq", "Equalizer", "Seven adjustable bands", self.edit_eq),
                ("rear", "Rear speaker level", rear_detail, self.adjust_rears),
                ("modes", "Listening modes", "Pure, Smart and Personal", self.show_modes),
                ("status", "Soundbar status", "Input, Atmos, rear speakers and firmware", self.show_status),
            ]
            if field(self.state, "playback").get("available") is True:
                playing = field(self.state, "playback")
                active = next(
                    (label for mode, label, _ in PLAY_MODES if mode == playing.get("mode")), "Original audio"
                )
                if auto_enabled:
                    options.insert(
                        0, ("play", "Playback override", "Choose sound for this title  •  " + active, self.play)
                    )
                else:
                    options.insert(0, ("play", "Play enhanced", "Current mode  •  " + active, self.play))
                if (
                    playing.get("mode") == "original"
                    and re.fullmatch(r"[a-f0-9]{24}", str(playing.get("resume_id", "")))
                    and any(mode == playing.get("resume_mode") and mode != "original" for mode, _, _ in PLAY_MODES)
                    and type(playing.get("resume_ms")) is int
                ):
                    seconds = playing["resume_ms"] // 1000
                    label = next(
                        (label for mode, label, _ in PLAY_MODES if mode == playing.get("resume_mode")),
                        "enhanced playback",
                    )
                    when = f"{seconds // 3600:d}:{seconds // 60 % 60:02d}:{seconds % 60:02d}"
                    options.insert(
                        1, ("resume", "Continue enhanced", f"{label}  •  {when}", lambda: self.play(True))
                    )
                if playing.get("mode") != "original":
                    options.insert(
                        1, ("skip", "Skip", "Jump 30 seconds, 2 minutes or 10 minutes", self.skip)
                    )
                    options.insert(
                        2,
                        (
                            "passthrough",
                            "Original audio",
                            "Resume the unprocessed track",
                            lambda: self.start_mode("original"),
                        ),
                    )
            if self.state.get("undo_available") is True:
                options.append(("undo", "Undo last change", "Revert the most recent change", self.undo))
            if self.state.get("backup_available") is True:
                options.append(
                    ("original", "Restore original settings", "Apply the original backup", self.restore)
                )
            hold = field(self.state, "long_pause")
            if (
                not auto_enabled
                and auto.get("needs_resolution") is not True
                and hold
                and field(self.state, "playback").get("idle") is True
            ):
                if hold.get("active"):
                    options.insert(
                        0, ("hold", "Cancel Long pause", "Return to the ten-minute timeout", self.long_pause)
                    )
                elif self.state.get("input") == "HDMI1":
                    options.insert(
                        1, ("hold", "Long pause", "Keep HDMI audio open for the next movie", self.long_pause)
                    )
            options.append(
                ("refresh", "Refresh status", "Read current soundbar settings", lambda: self.refresh(True))
            )

            if field(self.state, "immersive_match").get("active") is True:
                options = [o for o in options if o[0] in ("status", "refresh")]
                options.insert(
                    0, ("immersive", "End Immersive Match", "Restore the previous JBL EQ", self.immersive)
                )
            elif not auto_enabled and self.immersive_track():
                label = display(self.immersive_track().get("label"))
                options.insert(
                    0, ("immersive", "Immersive Match", f"Keep {label}  •  Temporary JBL EQ", self.immersive)
                )

            tv = field(self.state, "tv_speakers")
            tv_enabled = tv.get("enabled")
            if type(tv_enabled) is bool:
                detail = f"Switch to {speaker_output(not tv_enabled)}"
                if not tv_enabled and tv.get("ready") is not True:
                    detail = display(tv.get("detail"), "TV speakers are unavailable")
                options.insert(0, ("tv-speakers", speaker_output(tv_enabled), detail, self.toggle_tv_speakers))

            if auto_enabled:
                detail = display(auto.get("label"), "Applies when playback starts")
                if auto.get("needs_resolution") is True:
                    detail = "Turn Auto off to resolve the HDMI hold change"
                options.insert(0, ("auto", "Auto  •  On", detail, self.toggle_auto))
            elif auto.get("enabled") is False:
                detail = "Keep native audio and enhance compatible PCM on playback start"
                if auto.get("needs_resolution") is True:
                    detail = "Resolve the unconfirmed Kodi HDMI hold change"
                options.insert(0, ("auto", "Auto  •  Off", detail, self.toggle_auto))

            selected = next((index for index, row in enumerate(options) if row[0] == selected_key), 0)
            choice = self.choose(TITLE, [(title, detail) for _, title, detail, _ in options], selected)
            if choice < 0:
                return
            selected_key, _, _, callback = options[choice]
            result = callback()
            if selected_key in ("play", "skip", "passthrough", "resume", "immersive", "hold") and result:
                return


def main():
    selftest = "selftest" in sys.argv[1:]
    marker = Path(xbmcvfs.translatePath(SELFTEST_MARKER)) if selftest else None
    try:
        if selftest:
            marker.unlink(missing_ok=True)
        controller = Controller()
        state = controller.state()
        if selftest:
            firmware = state["device"]["firmware"]
            if re.fullmatch(r"[0-9.]{1,40}", firmware) and firmware != controller.key:
                marker.write_text(f"ok {TITLE} {firmware}\n", encoding="utf-8")
            return
    except (RemoteError, OSError) as error:
        if not selftest:
            xbmcgui.Dialog().ok(TITLE, str(error))
        return
    Remote(controller, state, xbmcgui.Dialog()).show()


if __name__ == "__main__":
    main()
