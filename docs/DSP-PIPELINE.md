# DSP pipeline and adaptations

**Official JBL names used in this pipeline:** **PureVoice 2.0** (MK2 dialogue optimization; library stage `VOC`), **SmartDetails** (MK2 detail/clarity processing; library stage `AudioSense`), **Flex rendering** (MK2 spatial renderer), **Smart Mode**, and **Personal Listening**. Our custom modes (**Surround Plus**, **Cinema Plus**, **Rear Clarity**, **Night Cinema**, **Flex Wide**, **Bass Focus**, **Immersive Match**) combine these stages with local stereo/comfort processing.

This document summarizes how the MK2 audio stages are used on the Ugoos while
the original JBL Bar 1300X keeps its own output path and protection. A fuller
lab reference is in `dsp-lab/README.md` and its topic documents (`controls.md`,
`flex.md`, `abi.md`, `comfort.md`, `bass.md`, `stereo.md`,
`broadcast-matrix.md`).

## What runs where

| Stage | Implementation and evidence |
|---|---|
| Decoding/remux | Private AArch64 FFmpeg build; custom `barpcm` filter sends interleaved float32 over a local anonymous socket pair. Compressed video and supported captions are copied into a temporary Matroska stream. |
| Original JBL PureVoice | Runs on the bar for normal listening. The original ARM user-space `libharman_voc.so`/hmvoc wrapper is used only for offline comparison/Immersive Match reference measurements. |
| MK2 PureVoice 2.0 | MK2 `libharman_dsp_prepp.so` vocal stage (`VOC`, marketing name **PureVoice 2.0**) on center channel 2 with its crossovers, periodicity/balance analysis and volume-dependent limits. |
| SmartDetails | MK2 **SmartDetails** stage (internal `AudioSense`) supplies time-varying detail/clarity gain; applied to full-range channels. Rear Clarity feeds only surround channels to the detector and applies gain to those channels alone. |
| Surround Plus | One MK2 preprocessor analyzes the program; a second detector analyzes rendered surrounds with program gain removed. Surrounds use the larger of the PureVoice 2.0/SmartDetails gains plus a clarity contour favoring presence over low-mid buildup. All outputs share one linked limiter. |
| Spatial rendering | MK2 Flex renderer runs with custom horizontal output geometry: fronts ±20°, center 0°, surrounds ±100° (six-channel) or ±97° with rear pair ±147° (eight-channel). These are virtual directions that approximate the width of JBL **MultiBeam 3.0**; the physical array is not present. |
| Room modes | MK2 Flex stereo fold with LFE input muted, 0.62 headroom multiplier and measured MK2 Mono/Stereo weights; writes program feeds to SL/SR while retaining front audio. |
| Stereo adaptation | Stateful common-center estimate for speech/spatial/rear modes; bounded tests check hard-pan leakage, anti-phase, silence and reconstruction. |
| Dynamics/clarity | Local DSP implements Night Cinema, Rear Clarity and Bass Focus; SmartDetails supplies the MK2 clarity/detail stage. No MK2 subwoofer calibration, amplifier control or driver protection is modified. |
| Physical bar | Original HDMI decode, post-processing, EQ, calibration, level controls and speaker protection remain on the original JBL. The Ugoos never sends driver slots, filter banks, firmware partitions or amplifier parameters. |

## Signal routing and formats

- The ARM worker verifies its pinned core signature/block layout, redirects
  library diagnostics away from PCM, and drops elevated privileges. The player
  `mix` wrapper verifies the installed file hashes (`audio.sha256`) before
  invoking the runtime loader. No ARM library is installed globally.
- The 64-bit `barpcm` filter preserves block timestamps and the final short
  frame. A 256-frame lookahead at 48 kHz is about 5.33 ms of internal buffering
  (not an end-to-end lip-sync measurement).

| Input | MK2 logical slots (incoming order) | Output |
|---|---|---|
| Mono | FC 2 | Six channels with source in center |
| Stereo | FL 0, FR 1, optional estimated FC 2, SL/SR 6/7 | Six channels |
| 5.1 / 5.1(side) | 0, 1, 2, 3, 6, 7 | Six-channel FLAC with original surround pair in rear pair |
| 7.1 | 0, 1, 2, 3, 10, 11, 6, 7 | Eight-channel FLAC, or six in Room modes |
| 7.1.2 / 7.1.4 | 7.1 plus 12/13 and optionally 14/15 | Full inputs through analysis; heights fold into adjacent horizontal pairs at 0.5 with related horizontal gain 0.8660254 |

Front and rear feeds share a linked sample limiter at 0.79 full scale with
gradual release. LFE starts as the original dedicated channel; Night Cinema
can attenuate it and no extra LFE is synthesized. Custom speaker crossover,
protection and downstream amplification remain on the bar.

The master reference comes from JBL One's 0–32 level. During active enhanced
sessions `volume.py` reads the bar master over UPnP about every three seconds
and estimates the step; a local pipe sends reference updates to the worker
(max 0.25 dB/block slew). After three missed readings the worker requests step
24 (no-boost reference). This never changes the bar's master control.

## Immersive Match

For original passthrough playback, Kodi's coded bitstream stays untouched:

1. The player checks source, active audio selection, passthrough state and the
   S16_LE HDMI carrier; it recognizes Kodi labels for TrueHD Atmos, DD+ Atmos
   and DTS-HD MA/X independently of base codec names.
2. A low-priority reader decodes up to 12 seconds around the current position
   to float32 stereo/multichannel presentation; no second HDMI stream or
   microphone is used.
3. The meter worker (`post-render/meter.c`, `spectrum.h`, `stage/stage.c`)
   produces a 20-band spectrum report. The controller compares original and
   MK2-style processing paths (including independent rear analysis when rears
   are available) and bounds the comparison to ±6 dB before averaging.
4. `immersive_fit.py` searches legal half-dB seven-band settings, preserving
   125 Hz, permitting only cuts at 250 Hz, limiting each movement to 1.5 dB,
   and checking modeled composite response.
5. A reversible session stores the prior EQ, verifies the bar revision/track,
   writes the temporary curve, verifies readback and restores only if no newer
   owner edit occurred. Silence, insufficient evidence or a close match leaves
   EQ alone.

The fit adapts tone; it cannot ride individual rendered objects or reproduce
moment-to-moment dynamics. See `docs/FIRMWARE-ANALYSIS.md` for the native
post-render path and why it was not installed on the live bar.

## Measurements and what they mean

Reference development measurements included:

- Quiet multichannel tests showed SmartDetails approaching +3 dB on full-range
  channels at step 6 and unity at step 24; unboosted LFE was sample-identical.
- Cascading original and MK2 voice paths on a strong 715 Hz tone produced about
  +5.94 and +6.00 dB individually (about +12.81 dB at step 12), motivating the
  temporary native PureVoice suppression during decoded voice modes.
- Rear Clarity raised a quiet rear 2 kHz tone by ~4.24 dB and a separate 180 Hz
  signal by ~2.01 dB; FL/FR/FC/LFE were sample-identical on the same inputs.
  Bass Focus attenuated 180 Hz by 1.50 dB.
- The same ARM runner, preprocessor and Flex library ran under QEMU with two
  isolated system-library sets and an original-firmware loader; 55
  mode/input-count combinations returned identical PCM. These tests do not
  prove real-time scheduling/CPU margin on the soundbar or live ALSA behavior.
- Surround Plus with a 0.27-peak 715 Hz center and quiet rear tones added
  measurable 2 kHz/180 Hz rear lift relative to Cinema Plus; fronts/LFE stayed
  identical below limiting in 5.1/7.1 trials.

## Limitations

- The MK2 physical driver layout, **MultiBeam 3.0** beamforming array, subwoofer tuning and amplifier
  protection are not replicated.
- Native Auracast, Roon Ready, Le Audio and independent broadcast radio are
  outside this implementation.
- Voice/detail stages depend on the matching vendor libraries and source
  material; protected/unsupported sources remain on original audio.
- The bar's own calibration, volume, speaker placement and room dominate the
  final acoustic result; subjective impressions are not measurements.
