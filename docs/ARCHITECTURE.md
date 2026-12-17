# Architecture

The system has three cooperating parts: the original JBL Bar 1300X, an Ugoos
CoreELEC/Kodi player, and a home-server controller. The bar is never reflashed.

## 1. Signal paths

### A. Original bitstream + Immersive Match

1. Kodi opens the source in ordinary passthrough (TrueHD Atmos, Dolby Digital
   Plus Atmos, DTS:X / DTS-HD etc.) so the JBL performs its native object
   decoding, renderer, calibration and protection.
2. A low-priority secondary reader on the Ugoos decodes a short compatible
   channel presentation (normally up to 12 seconds around the current point)
   without sending it to HDMI.
3. The meter/spectrum worker and the ARM32 MK2 comparison worker analyze that
   presentation. The controller projects the difference onto a bounded,
   legal seven-band JBL Custom EQ adjustment (`immersive_fit.py`).
4. The controller checks the bar revision/track, writes a private recovery
   record, applies the temporary EQ, verifies the result, and watches for a
   manual override, stop, track change or explicit return. It restores the
   previous EQ only if the temporary curve is still in place.

### B. Decoded MK2-derived playback

1. Kodi identifies the active video, audio selection, passthrough state and
   position. Eligible local/read-only library sources are reopened once at the
   current position with an enhanced local audio track; compressed video and
   supported captions are copied without re-encoding.
2. A private FFmpeg build includes the custom `barpcm` audio filter
   (`control/native-player/af_barpcm.c`). It decodes the selected audio to
   interleaved float32 and exchanges 256-frame blocks with an ARM32 worker over
   an anonymous local socket.
3. The worker (`dsp-lab/mix.c`) loads hash-pinned MK2 vendor libraries through
   an isolated loader/runtime, drops elevated privileges, applies the selected
   stage chain, runs a linked sample limiter and returns multichannel PCM.
4. The FFmpeg mux path encodes 24-bit FLAC at 48 kHz into a temporary loopback
   Matroska stream; the JBL receives six or eight channels of **PCM** over
   HDMI, uses its native EQ/speaker settings and does its own DAC/amplifier
   work. A temporary PureVoice-disable lease avoids double voice processing.
5. On stop or title change the temporary stream and worker are released and
   Kodi returns to ordinary playback.

## 2. Common modules

### Controller host (`control/`)

- `bridge.py` — private HTTP service and API endpoints (state, apply controls,
  listening modes, Immersive Match, long pause, Auto, TV placeholder). It is
  bound to `JBL_CONTROLLER_HOST:JBL_CONTROLLER_PORT`, accepts only configured
  local clients (controller host, localhost, Ugoos host), and requires a local
  bearer pairing key.
- `bar.py`, `native.py`, `tune.py` — JBL controls and readback/undo records via
  the local Home Assistant JBL integration component; equalizer, rear level,
  **Smart Mode**, **PureVoice**, **Personal Listening**, source/playback transport.
- `listening_auto.py`, `auto_hold.py`, `long_pause.py`, `keepalive.py` —
  automatic decisions driven by read-only Kodi notifications, HDMI hold
  management and long-pause handling.
- `immersive.py`, `immersive_session.py`, `immersive_fit.py`, `voice_session.py`
  — analysis, EQ projection, reversible session handling and temporary voice
  lease management.
- `playback.py`, `ugoos.py` — SSH transport to the Ugoos player and Kodi
  JSON-RPC calls; environment values are passed to the remote player.
- `cast_music.py`, `cast_device.py` — optional temporary local Cast playback
  path with local file conversion and single-track HTTP serving.
- `web/index.html` — local browser console (pairing key stored only in the
  browser session and controller state; no external origins allowed).
- `kodi/script.jbl1300x.companion/` — Kodi program add-on UI; reads the controller
  URL/key from its private `connection.json`.
- `s95f_copy.py` — placeholder only; optional TV speaker integration is not
  included. See `docs/LISTENING-IMPRESSIONS.md`.

### Ugoos player bundle (`control/player/`)

Built by `control/deploy_player.py` and uploaded to `JBL_PLAYER_ROOT` on the
Ugoos:

- `engine.py` — media probing, temporary Matroska stream, Kodi JSON-RPC
  control, seek/cue handling, subtitle/audio track selection, session state.
- `immersion.py` — parallel reader/meter/projection client for Immersive Match.
- `indexed.py`, `cue_index.py` — indexed Matroska seeking using video CuePoints
  (backed by the `cuepoints` helper).
- `auto_source.py` — read-only Kodi source observer for Auto mode.
- `immersive_formats.py`, `volume.py`, `cast_render.py` — supported format
  labels, read-only master-level reference and temporary Cast renderer.
- `mix`, `meter` — wrappers verified by `audio.sha256`; they run the ARM32
  worker and meter with the private runtime loader.

### DSP worker (`dsp-lab/`)

`mix.c` implements the stage routing for JBL MK2 **PureVoice 2.0** (`VOC`)
and **SmartDetails** (`AudioSense`), volume-reference slew, independent
surround detector, stereo/comfort processing, output layout choices and linked
limiter. The Flex renderer approximates **MultiBeam 3.0** width virtually. Vendor libraries (`libharman_dsp_prepp.so`, `libflex_rendering.so.2`,
and the original `libharman_voc.so` for comparison/Immersive Match) are extracted
from your own firmware; see `dsp-lab/vendor/README.md` and
`docs/DSP-PIPELINE.md`.

### Immersive Match meter and fit model (`post-render/`)

`post-render/meter.c`, `spectrum.h`, `stage/stage.c`, and `fit-lab/fit.py`
implement the analysis signal path and bounded EQ fit model. The full native
16-channel post-render experiments and limits are summarized in
`docs/FIRMWARE-ANALYSIS.md`.

## 3. Security and boundaries

- The controller exposes no arbitrary shell command or media URL endpoint.
- The web service uses a local pairing key, origin/host checks, no-store and
  restrictive security headers. It is intended for a trusted LAN; do not expose
  it to the Internet. Configure your firewall to allow only the Ugoos to reach
  the controller port.
- Player commands on the Ugoos are fixed engine actions; Kodi source URIs,
  titles and media bytes are not sent to the web UI.
- Optional TV integration is intentionally omitted from this repository.
- No firmware image is written to either device. The JBL power/volume/input,
  calibration, speaker protection, and TV firmware/boot files remain unchanged.
