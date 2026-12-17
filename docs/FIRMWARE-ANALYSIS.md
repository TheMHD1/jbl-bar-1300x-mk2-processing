# Firmware analysis: original Bar 1300X vs Bar 1300X MK2

This summary records the firmware differences and boundaries used to design the
Ugoos processing path. The companion repositories below contain the full
acquisition/unpacking method and device access references; no vendor firmware or
libraries are included here.

- Firmware acquisition/unpacking:
  <https://github.com/TheMHD1/jbl-bar-1300x-firmware-acquisition>
- Root access reference:
  <https://github.com/TheMHD1/jbl-bar-1300x-root-access>

## Platform comparison

| Component | Original Bar 1300/1300X | Bar 1300X MK2 |
|---|---|---|
| Firmware | `25.52.31.80.00` (older reference `23.16.21.80.00`) | `26.33.11.83.00` (OTA5) |
| Cloud/app identity | PID `208b`, fw UID `208B0ECB`, MCU `JBL_Bar_1300` | PID `211d`, fw UID `211D0ECB`, MCU `JBL_Bar_1300MK2` |
| Project / group | `MT8518_HARMANBAR` | `group_jblbar_G4_pro` |
| SoC / kernel / OS | MT8518, Linux 5.4.86, OneOS 3.0 | MT8696 P1V1, Linux 6.1, OneOS 4.0 |
| SCP / Wi-Fi | original platform | MT8532 SCP, `mt7921` |
| Main drivers | 6 racetrack, 5 tweeters, 4 upward | 8 racetrack, 7 tweeters, 4 upward |
| Rear drivers per speaker | 1 racetrack, tweeter, upward driver + 2 passive radiators | 2 racetrack, full range + upward driver |
| Bluetooth main/rear | 5.0 / 5.2 | 5.3 / 5.4 |
| MCU package size | ~1.70 MB | ~5.09 MB |
| User space | ARM32 hard-float, glibc 2.35 | ARM32 hard-float, glibc 2.35 |

The original bar stays on its own firmware and hardware. None of the MK2
firmware, boot images, MCU images, amplifier limits or driver coefficients are
installed on it.

## Official JBL feature names

- **PureVoice** (original Bar 1300X) / **PureVoice 2.0** (MK2): JBL's automatic dialogue optimization; internally the MK2 stage is `VOC` in `libharman_dsp_prepp.so`.
- **SmartDetails**: JBL MK2 detail/clarity enhancement; internally `AudioSense` in the same preprocessor library.
- **Flex rendering**: the MK2 spatial renderer (`libflex_rendering.so.2`) used here with adapted virtual speaker geometry.
- **MultiBeam 3.0**: JBL MK2's physical beamforming array; not replicated by this software.
- **Smart Mode** and **Personal Listening**: JBL bar controls preserved and used by the controller.

## Audio graph findings

- Original and MK2 product archives use logical ALSA/WAMP routes
  (`hmpp_hw`, `hmprepp`, `hmvoc`, `Playback_speak_normal`); MK2 declares 16
  preprocessor outputs into a 32-output graph, while the original graph is
  smaller. These are logical channels, not physical driver identities.
- Both generations expose seven-band equalizer support in the DSP client and
  UI. Earlier assumptions of a three-band limit were incorrect: the recovery
  path is legacy migration code, not a slider cap. The controller still uses
  only the evaluated original bar's legal seven-band controls.
- MK2 adds or names additional processing paths: **PureVoice 2.0** (`VOC`), **SmartDetails** (`AudioSense`), Flex rendering, Smart Auto/PCM distinctions and extra UI modes. Original **PureVoice**, **Smart Mode** and **Personal Listening** remain distinct controls on the original bar.
- The MK2 libraries extracted for this project:
  - `libharman_dsp_prepp.so` — SHA-256
    `14ed79fd3eb80234923d158bc44e56ade9fc6bab8bcb95437af4120552aca979`
  - `libflex_rendering.so.2` — SHA-256
    `175db43795b277fd054ff5b4a4565f98528b83cbac289085da1d9597de2f683c`
  - Original `libharman_voc.so` — SHA-256
    `8d6b9cca7d8d567a447f9c95e4d391442d0e10711ed92a5bd7d8a34f529dfa4d`
  Obtain these from your own authorized firmware via the companion repository;
  do not redistribute them.

## Native 16-channel post-render investigation

The ideal placement for the MK2-derived stages would be directly after the
JBL's native decoder/channel mixer, where all 16 logical PCM slots are
available. The reference project investigated that path in isolation:

- An ARM32 post-render processor and a private ALSA host application were built
  and tested with synthetic inputs and a null sink. A fixed-block adapter
  removed one 256-frame queue; four timed runs covered 15,000 DSP blocks, all
  DSP calls fit a 5.33 ms budget, with a small number of late deliveries when
  wake time was included. Protected words stayed unchanged in the synthetic
  test.
- A joined original mixer → MK2 stage replay verified channel coefficients and
  bit-exact behavior on synthetic comparisons (e.g. quiet rear bed/height
  settling at about +3.00 dB with loud fronts at unity; center voice test
  gaining about 6.002 dB).
- No supported way was found in the ordinary Bar 1300X controls/runtime to
  attach that private ALSA host to the live post-render path. Cross-flashing
  MK2 firmware or replacing the live audio graph was outside the safe tested
  path and was not done.

The installed production-style path therefore runs the selected MK2 processing
on the Ugoos (decoded video modes and Immersive Match), leaving the soundbar's
native decoder and protections intact. A future supported vendor audio-host
interface would be required to move the filter entirely inside the bar.

## Microphone / calibration notes

- Both firmware generations use the main-bar microphone channels for stock
  room calibration and drive the detachable speakers as test sources. No
  supported rear-speaker microphone capture path was established.
- Panel-microphone timing checks can guide TV/bar alignment at the screen, but
  cannot determine arrival at the listener's seat or identify individual
  drivers. No permanent calibration, delay or bass changes are made by this
  repository.
- Original calibration and acoustic data remain on the bar; the project only
  adjusts ordinary EQ/rear/voice controls and restores them when asked.

## Safety boundaries

- No firmware flashing, boot modification, service replacement or vendor
  library installation on the JBL.
- No key/credential material or personal device data is included in this
  repository.
- Firmware remains subject to JBL/Harman's rights; use only on devices you own
  or are authorized to analyze.
