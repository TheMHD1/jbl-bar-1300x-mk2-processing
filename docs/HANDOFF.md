# Technical handoff and open items

This is a sanitized engineering handoff for the MK2-processing-on-original-bar
setup. It describes what was built, what worked, what was intentionally left
out, and what to examine next.

## What is running in the reference setup

- **JBL Bar 1300X (original):** firmware `25.52.31.80.00`, stock decoder,
  amplifier, wireless rears, speaker protection, calibration and room settings
  preserved. Only ordinary user controls (EQ, rear level, Smart Mode, PureVoice,
  Personal Listening, source/volume readback) are read/changed; temporary EQ and
  voice leases are restored automatically.
- **Ugoos (CoreELEC/Kodi 22):** program add-on and an isolated player bundle
  using:
  - MK2 preprocessor stages (`libharman_dsp_prepp.so`: JBL **PureVoice 2.0**
    (`VOC`) and **SmartDetails** (`AudioSense`)) plus a second independent
    surround detector;
  - MK2 Flex renderer (`libflex_rendering.so.2`) with custom horizontal geometry;
  - local stereo common-center estimator, clarity/night/bass processing, linked
    limiter and read-only master-level follow;
  - temporary FFmpeg `barpcm` filter/Matroska stream with video copy and
    selected captions;
  - indexed seeking helper (`cuepoints`) and meter worker for Immersive Match.
- **Home server:** controller service (`bridge.py`) with local web console and
  Kodi add-on; JBL local API access through the public Home Assistant
  `JBL_Soundbar` integration component; SSH/Kodi JSON-RPC control of the Ugoos;
  pairing key/private state in ignored local `state/`.

## Verified behaviour (reference build)

- Decoded mono/stereo/5.1/7.1 video modes ran through the MK2-derived stages
  with 6- or 8-channel 48 kHz PCM output over HDMI; video and captions were
  copied and playback stopped/returned cleanly.
- Original passthrough remained native for TrueHD Atmos, Dolby Digital Plus
  Atmos and DTS:X (with Neural:X) while Immersive Match temporarily adjusted
  and restored the bar's Custom EQ.
- Surround Plus's independent surround detector provided extra rear lift/clear
  clarity on quiet effects with an upper limit; 7.1 pair checks, Room mono mode,
  Stereo/Dialogue/Standard presets, Original audio, seek/skip and continuation
  behaviour were exercised.
- Long-pause HDMI hold, Auto selection, manual override priority, PureVoice
  restoration and indexed seeking were validated in the reference environment.
- Offline DSP qualification covered 55 mode/input-count combinations with
  identical PCM across isolated runtime environments; core player/controller/
  format tests passed. These are engineering results from the reference setup,
  not a guarantee for every Ugoos, source or receiver chain.
- Cast music path was demonstrated for a local file through the temporary
  stereo-to-JBL Cast flow; streaming subscriptions and TV ecosystems were not
  intercepted.

## What is not included / not achieved

- **No on-bar 16-channel MK2 processor.** The isolated post-render/ALSA studies
  worked synthetically but there is no supported hook in the original bar's
  live audio path. Flashing or replacing the live graph was not attempted.
- **No TV integration code.** TV speaker side reinforcement was explored as an
  optional S95F side-channel possibility (see `LISTENING-IMPRESSIONS.md`), but
  TV-specific utilities/pairing/routing are intentionally not part of this
  repository; the controller contains only a disabled placeholder.
- **No MK2 hardware features:** **MultiBeam 3.0** array, native Auracast/broadcast
  radio, Roon Ready certification, MK2 subwoofer tuning/amplifiers and
  cross-model wireless pairing are not added.
- **No firmware flashing or cross-model driver transplant.** The original bar
  remains on original firmware; MK2 libs only run in the user-space Ugoos worker
  and are supplied by the user from their own firmware.
- **No blind listening proof.** The perceptual gains noted in
  `LISTENING-IMPRESSIONS.md` are subjective. Seat-level room measurements,
  ear-height timing/lip-sync validation and controlled level-matched A/B tests
  remain useful follow-up work.

## Suggested next steps

1. Re-run listening checks at the listening position for dialogue intelligibility,
   rear effects/clarity and overall immersion (original vs Surround Plus /
   Cinema Plus / Rear Clarity / Immersive Match).
2. Validate lip-sync at ear height if adding an optional TV/extra speaker path;
   preserve existing original-bar audio sync while testing.
3. Improve transport reliability around seeks/long pauses and TV/EDID recovery;
   keep source-track and EQ restoration transactional.
4. If a vendor-supported post-render audio host or recoverable development unit
   becomes available, re-evaluate the native 16-channel adapter with real channel
   maps, gain, format and deadline measurements before any on-bar integration.
5. Keep vendor firmware/libraries and personal state out of public repositories;
   audit environment/key files before sharing logs or diagnostics.

## Recovery checklist

- Return Kodi to **Original audio** and stop playback.
- Use **Restore original** / **Undo** in the controller, or restore the baseline
  EQ, rear level, PureVoice and Smart Mode in JBL One (saved baseline defaults
  are configured on first controller run).
- Disable the controller user service, remove the Kodi add-on/player bundle and
  temporary firewall rule; delete local state/config if no longer needed.
- Check HDMI 1, low master level, rear connection/battery and original bar
  settings before handing the equipment back to normal use.
