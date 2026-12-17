# Bass clarity on the JBL Bar 1300X and 1300X Mk2

Offline comparison of the original 25.52.31.80.00 and Mk2 26.33.11.83.00 firmware archives. An active JBL SmartBass, AI Sound Boost or dedicated bass transient effect remains unverified in these builds. The evidence does support a reversible source-side cut for excess lower-mid energy. Acoustic benefit depends on the source and where the excess occurs.

## Verified processing

| Path | Evidence and behavior |
|---|---|
| Bass button | Original `audio-ui` `Key_BassBoost` `0xbb9f0` and Mk2 `BassBoostKey` `0x247390` send `com.harman.dsp.SetBassLevel`. The command-name references are at `0xbbb3c` and `0x247634`, and the `dsp-client` handlers are at `0x99a48` and `0xa705c`, respectively. These are user bass-level controls. The separate original `Key_BassBoostDeep` at `0xa2d54` logs `not implement`. |
| Original bass management | The product `alsa_harmanpp/libharman_dsp.so` identifies bass management. It exports `Process` at `0x3454`. Its normal chain at `0x3d68` calls EQ and delay routines. It separately exports a limiter. Product `etc/asound-product.conf` defines `hmpp_bm` with `atmos_cert` downstream and routes the normal `hmprepp` through `hmvoc`. The amplifiers' normal per-driver response remains unverified. |
| Mk2 source gain and LFE routing | Product `alsa-harmanprepp/libharman_dsp_prepp.so` dispatch at `0x22054` handles command 70 as a scalar bass-gain setting. Command 68 logs sixteen mixer values and describes that control as unsupported in OneOS 4.1. Product `alsa_harmanpp/libharman_dsp.so` dispatch at `0x3bec8`, command 79, selects a 0 or +10 dB LFE contribution on two mixer inputs. Those values come from the command argument, independent of the instantaneous audio level. The integrated Flex test also observed bass redirected to LFE from a non-LFE impulse. [Flex replay results](flex.md) |
| Mk2 SmartDetails | The Mk2 AudioSense stage derives a slow gain from loudness measurements and applies it across the whole 16-channel block. Its detector and gain calculation are separate from the bass gain and LFE routing controls. The existing native replay verifies that full-band effect. [SmartDetails trace](controls.md) |
| Mk2 postprocessing and physical path | The product postprocessor includes calibration gain and EQ, subwoofer model selection, muting and multichannel routing. The `hm_dsp_avc_*` module logs group reference energy and final group gain. These controls address system gain, calibration or output routing. Amplifier firmware, physical excursion behavior and driver-level response remain outside the source-audio test. |

## Dolby algorithms present in both builds

Both `usr/lib/libatmos.so` files export Bass Enhancer and Virtual Bass routines. `dap_cpdp_bass_enhancer_enable_set` is at original `0x1bac40` and Mk2 `0x1adbb4`. `DAP_CPDP_PVT_virtual_bass_process` is at original `0x204fcc` and Mk2 `0x1f7e68`. These names identify Dolby DSP capabilities independently of JBL's user-facing Bass button. The original and Mk2 `libppcmodel.so` calls to set enhancer enable, boost, cutoff and width start at `0x22580` and `0x23dc0`, respectively. Both `libatmos.so` Bass Enhancer initializers (`0x1b7534`, `0x1aa4b0`) clear the field at DAP state offset `0x858`, which the enable setter writes. Both Virtual Bass initializers (`0x1ca2b0`, `0x1bdb70`) start the mode at 0 at DAP state offset `0x13e4`, the field written by the mode setter.

The three shipped product pages `2ch_pcm`, `other_pcm` and `stereo_listen_mode` set `PARA_DAP_SET_TUNING_ENABLE` (`0x00800006`) to 0 on both builds. This disables the PPC XML-tuning path. A product profile that activates either Dolby bass function, a replay with product parameters, and any connection to SmartBass or AI Sound Boost remain unverified.

## Source-side audition

For a clip whose main-channel sound is thick around 180 Hz, the existing [listening utility](../docs/DSP-PIPELINE.md) can create a separate lossless A/B pair. Bass focus applies a 1.5 dB peaking cut at 180 Hz with Q 1 on FL, FR, FC and the surrounds. The EQ skips the dedicated LFE input. The same graph has a linked sample limiter, which can affect LFE when it engages.

```sh
python3 compatibility/sound/sound.py clip.mkv bass-reference.wav --mode reference
python3 compatibility/sound/sound.py clip.mkv bass-focus.wav --mode reference --bass-focus
```

End-to-end verification used a generated three-second, 48 kHz 5.1(side) fixture below limiter engagement and compared decoded WAV samples. The 180 Hz front and surround tones measured −1.500 dB, the 1 kHz front tone measured −0.050 dB, and the 60 Hz LFE channel was sample-identical. This measures a specific reduction in source energy. Listening at the same playback level can establish whether the change improves the user's clip. This audition processes decoded PCM and the original track remains available for object-based playback.

Addresses refer to ELF virtual addresses. The compared product members and their SHA-256 hashes are recorded in [the processing notes](../docs/FIRMWARE-ANALYSIS.md). The Dolby and UI call sites were checked against ARM disassembly, and the DAP profile values against both archives' page lists and element pools. Measurements used synthetic PCM offline.
