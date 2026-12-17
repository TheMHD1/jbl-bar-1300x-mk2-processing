# JBL Bar 1300X — MK2 audio processing on the original Bar 1300X

Documentation and source code for running selected audio-processing stages from
the **JBL Bar 1300X MK2** firmware (`26.33.11.83.00`) on an **original JBL Bar
1300X** (`25.52.31.80.00`) using an **Ugoos** CoreELEC/Kodi player and a small
home server — without flashing, replacing or modifying the soundbar's firmware,
boot files, amplifier tuning or speaker protection.

The original bar keeps its own decoder, seven-band EQ, **JBL Smart Mode**, **JBL PureVoice**, wireless rears and protection. The Ugoos handles additional processing for
compatible decoded Kodi video and sends multichannel PCM over HDMI; for
passthrough playback, a short comparison can instead apply a bounded temporary
EQ adjustment on the bar while keeping the original bitstream.

> **Authorized testing only.** This is a firmware-analysis and interoperability
> research project for devices you own or are explicitly authorized to test.
> No vendor firmware images or libraries are included in this repository.

## Recorded listener impressions

The biggest perceived improvements recorded during listening were:

- **Dialogue immersiveness** — JBL **PureVoice 2.0** + **SmartDetails** modes made speech clearer, more forward and more involving in busy film mixes, especially with Surround Plus.
- **Rear speaker performance and clarity** — the wireless rear speakers sounded
  more active, present and detailed; quiet effects and surround cues were
  easier to hear with the independent surround detector and clarity shaping.
- **Overall spatial presentation** — a wider, more enveloping soundstage with
  clearer placement cues, while keeping the bar's original protections.

These are subjective listener impressions, not blind or level-matched A/B
results; see [`docs/LISTENING-IMPRESSIONS.md`](docs/LISTENING-IMPRESSIONS.md)
for the notes and caveats.

**Optional TV speaker side note:** using a Samsung S95F TV's speakers as an
extra side/rear reinforcement channel was explored as a possibility alongside
the bar. It is not required and is not included in this repository; a brief
high-level note is in the impressions document.

## What the project does

**Official JBL feature names used here:** **PureVoice / PureVoice 2.0** (JBL dialogue optimization; internal MK2 stage `VOC`), **SmartDetails** (JBL MK2 detail/clarity processing; internal stage `AudioSense`), **Flex rendering** (MK2 spatial renderer), **Smart Mode**, and **Personal Listening**. **MultiBeam 3.0** is JBL's MK2 physical beamforming array and is not replicated in hardware. Project listening modes built on these stages include **Surround Plus**, **Cinema Plus**, **Rear Clarity**, **Night Cinema**, **Flex Wide**, **Bass Focus** and **Immersive Match**.


| Feature | How it works |
|---|---|
| **Immersive Match** (original bitstream kept) | Kodi stays on original audio / passthrough (TrueHD Atmos, DD+ Atmos, DTS:X). The Ugoos analyzes a short compatible PCM presentation in parallel, compares stock and MK2 processing, fits a bounded adjustment to the JBL's seven-band Custom EQ, applies it temporarily, and restores the previous EQ on stop/track change or explicit return. |
| **Surround Plus** | Decoded video (stereo, 5.1 or 7.1/7.1.4) runs through **MK2 PureVoice 2.0** (`VOC`), **SmartDetails** (`AudioSense`), a custom-geometry Flex renderer and an independent surround clarity detector; outputs 6- or 8-channel 48 kHz PCM over HDMI. Requires both wireless rears. |
| **Cinema Plus** | **MK2 PureVoice 2.0** and **SmartDetails** followed by the Flex renderer with adapted speaker layout. |
| **Rear Clarity** | **SmartDetails** listens to surround channels separately; a clarity contour favors presence while reducing low-mid buildup. |
| **Night Cinema** | **PureVoice 2.0 + SmartDetails** with linked compression of loud passages across channels. |
| **PureVoice 2.0 + SmartDetails / MK2 PureVoice 2.0 / SmartDetails** | Individual JBL MK2 dialogue optimization and detail/clarity stages without the wider layout. |
| **Flex Wide / Bass Focus / Room mono / Room stereo** | Adapted spatial spread, low-mid cut, or a fold for detached wireless rears while keeping fronts audible. |
| **Original audio** | Returns to the source track, including Atmos/DTS:X passthrough when available. |
| **Control** | Local web console and Kodi add-on for EQ, rear level, PureVoice, Smart Mode, Personal Listening, listening modes, Auto, long pause and undo/restore. |
| **Local Cast music** | Optional Wi-Fi playback path that renders a stereo track through the MK2-derived stages and serves one temporary stream to the bar's Cast receiver. |

**Not included / not claimed:** flashing MK2 firmware onto the original bar,
the **MultiBeam 3.0** physical driver/beamforming array, native Auracast/Roon Ready features,
MK2 subwoofer/crossover/limiter tuning, or a native 16-channel adapter inside
the JBL audio graph. The reference bar remains on `25.52.31.80.00`.

## How it was done

```text
Kodi (Ugoos CoreELEC)
  ├─ original playback/passthrough ──► HDMI ──► JBL decoder/renderer/EQ/amps
  │     └─ parallel analysis (Immersive Match: score → bounded JBL EQ change)
  └─ eligible decoded video
        └─ private FFmpeg + barpcm filter  (float32 over local socket)
              └─ ARM32 DSP worker
                    ├─ MK2 libharman_dsp_prepp.so (Voice / AudioSense)
                    ├─ MK2 libflex_rendering.so.2 (Flex renderer)
                    └─ local stereo/comfort/limiter stages
                          └─ 24-bit multichannel FLAC in Matroska (video copied)
                                └─ Kodi HDMI ──► JBL receives 6/8-ch PCM

Home server
  └─ controller (bridge.py) ── HTTP UI / Kodi add-on ──► JBL local API
        ├─ Home Assistant JBL integration component (mTLS local API)
        └─ SSH to Ugoos (Kodi JSON-RPC, player bundle deployment)
```

The MK2 firmware and the original firmware were unpacked and compared offline
to identify the stages, channel maps, parameter interfaces and safe runtime
boundaries. Required vendor libraries are extracted from your own firmware; no
vendor binaries are redistributed here. For the full technical account see:

- [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) — controller, Ugoos player and data flow.
- [`docs/INSTALLATION.md`](docs/INSTALLATION.md) — build and deployment steps.
- [`docs/DSP-PIPELINE.md`](docs/DSP-PIPELINE.md) — MK2 stages and adaptations.
- [`docs/FIRMWARE-ANALYSIS.md`](docs/FIRMWARE-ANALYSIS.md) — original vs MK2 findings.
- [`docs/HANDOFF.md`](docs/HANDOFF.md) — technical status, limits and open questions.
- [`docs/LISTENING-IMPRESSIONS.md`](docs/LISTENING-IMPRESSIONS.md) — recorded impressions and TV side note.

## Companion repositories (helpful prerequisites)

- **Root access / local device control and key retrieval:**
  <https://github.com/TheMHD1/jbl-bar-1300x-root-access>
  Documents the local access procedure for the original Bar 1300X, used for
  firmware research, key retrieval and device diagnostics.
- **Firmware acquisition and unpacking:**
  <https://github.com/TheMHD1/jbl-bar-1300x-firmware-acquisition>
  Requests and unpacks the MK2 HUI package and the original Bar 1300 update ZIP;
  used to extract the MK2/original vendor libraries and inspect the audio graph.

## Hardware / software prerequisites

- **Soundbar:** original JBL Bar 1300X on firmware `25.52.31.80.00`, with both
  wireless rear speakers available for the surround modes.
- **Player:** Ugoos (ARM64) running CoreELEC/Kodi 22 with SSH access and local
  Kodi JSON-RPC (web server) enabled. Define the Ugoos paths in your env file.
- **Home server:** Linux with Python 3.11+, network access to the speaker and
  SSH access to the Ugoos.
- **Local JBL integration:** a copy of the public MIT-licensed
  `MrBearPresident/JBL_Soundbar` component containing
  `custom_components/jbl_integration`, configured via `JBL_COMPONENT_ROOT`.
  Home Assistant Python packages are listed in `control/requirements.txt`.
- **Cross toolchains** for building ARMv7 hard-float (`dsp-lab`) and AArch64
  (`native-player`, `seek-lab`, `post-render`) components, plus the vendor
  libraries extracted from your own authorized firmware.
- **Optional TV side reinforcement:** a compatible TV with a separate TV audio
  path; not required and not included as code here.

## Repository layout

| Path | Contents |
|---|---|
| `control/` | Controller service (`bridge.py`, `bar.py`, `native.py`, …), web console (`web/`), Kodi add-on (`kodi/script.jbl1300x.companion/`) |
| `control/player/` | Ugoos player engine, Immersive Match reader/projection, indexing, Cast renderer, wrappers |
| `control/native-player/` | Custom FFmpeg `barpcm` audio filter source, patch and build script |
| `control/seek-lab/` | Indexed seek helper (`cuepoints.c`) and build script |
| `dsp-lab/` | ARM32 DSP worker sources/headers (`mix.c`, `blocks.h`, `flex.h`, `stereo.h`, `comfort.h`, …), docs, build script and vendor-library manifest |
| `post-render/` | Immersive Match meter/spectrum/fit sources and build script (reference/experimental native-adapter notes in docs) |
| `docs/` | Architecture, installation, DSP pipeline, firmware analysis, handoff and impressions |
| `config.example.env` | Environment template (fill in locally; never commit the real file) |

## Quick start

1. Read [`docs/INSTALLATION.md`](docs/INSTALLATION.md) and obtain the vendor
   libraries from your own firmware using the firmware acquisition repo.
2. Build the DSP worker, native FFmpeg filter, cuepoints helper and meter.
3. Install Python requirements, configure `~/.config/jbl-1300x.env`, clone the
   public JBL Soundbar Home Assistant integration and set `JBL_COMPONENT_ROOT`.
4. Pair the controller locally (`control/pair.py`), start the service
   (`control/jbl-listen.service`), and run `install_kodi.py` /
   `deploy_player.py` from `control/`.
5. Open the local web console or Kodi → Program add-ons → **JBL Bar 1300X**.

## Legal and safety

This repository documents interoperability research and local playback
software. It does not include vendor firmware, vendor libraries, access
credentials, device identifiers, pairing data, or owner media. Use only on
devices and media you own or are authorized to use. Firmware and app reverse
engineering remain subject to the original authors' rights; see
[`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md).
