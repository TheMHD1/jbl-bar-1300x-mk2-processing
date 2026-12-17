# JBL Bar 1300X MK2 SmartDetails and PureVoice

Firmware 26.33.11.83.00 ships SmartDetails and PureVoice together in `alsa-harmanprepp/libharman_dsp_prepp.so`. The library calls SmartDetails **AudioSense** and PureVoice **VOC**. AudioSense computes a slowly varying gain from the loudness of preprocessed detector copies and applies the gain to the whole 16-channel audio block. VOC derives a separate gain from center-channel spectral and multichannel level measurements, then applies it to the center channel’s middle band. The original model’s separate `libharman_voc.so` has its own processing path.

## Product controls and packet layout

The product archive’s `etc/asound-product.conf` gives `hmprepp` 16 output channels, normal mode 0, model 0 and machine 28. `hmprepp` feeds `hmpp_hw`, which has 32 outputs. The `hmprepp` plugin registers `HM VOC SWITCH` as an on/off enum and `HM SMART DETAIL` as an integer control with range 0–10 and step 1 at `0x96f0`. A nonzero SmartDetails value enables the library’s processor. The control’s integer range does not correspond to effect intensity.

The plugin reads the two switches at initialization and on ALSA control changes. The gate at `0x7c40` requires a bar-like product and allows the switches only for `HM AUDIO SOURCE` index 4 (TV) or 5 (HDMI) and `HM EQ MODE` index 2. The plugin’s source labels at `0x24404` are AUX, BT, WIFI, USB, TV and HDMI in that order. The normal-start values in `libharman_dsp_prepp.so` include AudioSense off. The direct library replay sets the switches after initialization, so the plugin’s source and mode gate is outside that replay.

The actual export at `0x79c0` is `hm_dsp_prepp_set_parameter(context, packed_words, word_count)`. The wrapper inserts `0x21000` for its internal dispatch. `hmprepp` uses the packed message writer at `0x6b18`, and the library validates it at `0x8430`. For `n` payload words, the plugin’s packet contains two headers, `n` payload words and a trailer. All words are 32-bit little endian.

| Word | Value for the shipped 1300X MK2 configuration |
|---|---|
| `header[0]` | `(command << 12) \| (n - 1)` for nonempty payload. Model 0 leaves the flag nibble at bits 26–29 zero. |
| `header[1]` | `0x001c001c`. The two 16-bit machine fields are both 28. |
| Payload | Exact words specified below. Encode floats as IEEE float32. |
| Trailer | `(XOR of the eight header bytes << 8) \| XOR of all header and payload bytes`. |

Plugin `_snd_pcm_hmprepp_open` at `0xa750` populates model and machine at object offsets `0x38` and `0x3c`. Initialization at `0x69d0` stores them into the packet globals `0x24430` and `0x2442c`, respectively. For example, the SmartDetails enable packet is `[0x0005e000, 0x001c001c, 0x00000001, 0x0000e5e4]`. The PureVoice enable packet is `[0x00057000, 0x001c001c, 0x00000001, 0x00007574]`.

| Command | Payload | Plugin wrapper VA | Library behavior at `0x22054` |
|---|---|---|---|
| `0x57` | `uint32` PureVoice enable, typically 0 or 1 | `0x6e5c` | `0x1e674` selector 0. Resets VOC processing state on an enable transition and sets a transition flag for one-block wet/dry fade. |
| `0x58` | `float32` PureVoice inverse volume multiplier | `0x6e04` | `0x1e674` selector 1. Stores VOC state offset `+0x34`. |
| `0x59` | Two `float32` values, PureVoice volume dB thresholds | No call found among the stock switch/volume wrappers | `0x1e674` selector 2, offsets `+0x4c/+0x50`. Requires the first threshold to be strictly below the second. A bad range logs an error. |
| `0x5e` | `uint32` SmartDetails enable, typically 0 or 1 | `0x6da8` | `0x1fbe0` selector 0. Stores the AudioSense enable flag. |
| `0x5f` | `float32` SmartDetails inverse volume multiplier | `0x6d4c` | `0x1fbe0` selector 1. Stores AudioSense state offset `+0xb8`, the multiplier for detector samples. |
| `0x63` | `uint32` SmartDetails system volume step, 0–32 | `0x6cf0` | `0x1fbe0` selector 2, offset `+0x08`. Values above 32 log an error and leave the previous step in place. |

The plugin gets both volume arguments from the ALSA `music` element during startup (`0x96f0`) and on changes (`0x82a0`). `vol_conv2step` at `libplatform_hal.so:0x64620` converts raw music volume via `0.1001 × raw − 100 dB`, then quantizes against the curve. `volume_table_update` at `0x6427c` selects the default curve for the Bar 1300 MK2 and computes `expf(-0.11513f * volume_dB)` at `0x64374–0x64384`. The return at `0x6472c` selects the inverse multiplier for the quantized step. This reverses the master-volume attenuation for the detectors. The 33-entry default dB curve starts at HAL VA `0x95e78` (file offset `0x85e78`).

```text
-100, -68, -64.5, -61, -57.5, -54, -50.5, -47, -43.5, -40.5, -37.5,
 -35, -32.5, -30, -28, -26, -24, -22, -20, -18, -16, -14, -12, -10,
  -8,  -7,  -6,  -5,  -4,  -3,  -2,  -1,   0
```

## AudioSense signal and control path

The PrePP float processing graph at `0x21560` invokes AudioSense at `0x1f22c` through the call at `0x2161c`. That routine backs up the 16 input channels, scales the detector copies by the inverse volume multiplier, and applies four biquad stages to each copy. The stock first two stages are 150 Hz, Q 0.7071, type 2 second-order high-pass. They form a fourth-order high-pass together. Stages 3 and 4 have type 0 and unity transfer. The cutoffs and types at `0x293a0` come from the embedded tuning block at `0x28da0`, transferred by `0x23180` and passed to the detector initializer at `0x1f8e4`. The coefficient generator `0x12e58`, reached through `0x139e0`, establishes the high-pass and unity responses. The routine restores the untouched audio from the backup and calls PureVoice before the later global audio multiply. The scalar from AudioSense at state offset `+0xe78` in this processing frame enters the output multiply at `0x216d0–0x21704` for all 16 channels.

The loudness detector at `0x1f3b8–0x1f4b8` uses `10*log10(sum(weight[ch]*detector_sample²)/1024 + 1e-18) - 0.691` at 48 kHz, one window per 1024 samples or 21.33 ms. The sequence of slot weights at `0x292d8` is `[1, 1, 1, 0, 0.7071, 0.7071, 0.7071, 0.7071, 0.1, 0.1, 0.1, 0.1, 0.1, 0.1, 0.1, 0.1]`. The LFE slot contributes zero to the measurement. The gain still applies to the LFE output.

The 33-float volume-step table at `0x29318` supplies a nominal boost ceiling. The output bound subtracts 1 dB from that value with the stock internal factor. The gain clamp applies the upper bound first, then the lower bound of 0 dB. The step comes from system volume, while the SmartDetails on/off control starts or stops gain application.

| System volume step | Embedded table value | Effective maximum AudioSense gain |
|---|---:|---:|
| 0 | 0 | 0 dB |
| 1–20 | 4 | +3 dB |
| 21 | 3 | +2 dB |
| 22 | 2 | +1 dB |
| 23 | 1 | 0 dB |
| 24–32 | 0 | 0 dB |

Default target loudness is −22, formed by two tuning fields `−18` and `−4`. Each active window updates the smoothed loudness using coefficient 0.30 when the measured loudness is more than 10 above the current estimate, 0.0002 when it is at least 4 below the estimate, and 0.05 otherwise (`0x1f4c8–0x1f508`, `0x1f738`). Initial loudness is −80. The requested control state is `clamp((-22 − smoothed_loudness)/2, −0.5, table[step]/2)`, where one control unit converts to 2 dB audio gain (`0x1f560–0x1f604`). The final output bound uses a separate calculation at `0x1f34c–0x1f38c`. It subtracts `state_factor/2` from the nominal upper control bound and adds it to the nominal lower control bound. The stock state factor starts at 1 and has a per-block multiplier of 1, making the final lower output bound 0 dB and giving the effective upper limits above.

A second smoother approaches the requested control state. Within 0.5 control units it uses coefficient `0.0001`. Otherwise it uses `1 − exp(−window_ms / time_constant_ms)`, selecting separate coefficients for falling and rising gain. Both time constants start at 1000 ms and ramp toward 5000 ms over 5 seconds of detector windows. The smoothed control state maps to amplitude target `10**(state * 0.1)`. The gain moves toward that target by `(target − current_gain) * frames_per_call / 1024` per processing block, with the native limits applied to the accumulated gain (`0x1f41c–0x1f474`, `0x1f568–0x1f704`). The routine writes one multiplier per block.

Quiet detection uses a floor of −80 with an 800 ms entry setting and a 40 ms exit setting, expressed in detector windows. The initial quiet-window counter is primed to 1000. Entering quiet clears the linear gain step, resets the loudness estimate to the floor and restores the short time constants. Returning to active audio recomputes the segment’s average loudness and may shorten the gain overshoot after a >2 dB jump. The relevant branches are `0x1f62c`, `0x1f770` and `0x1f810`. Disabling AudioSense immediately supplies gain 1, while keeping the detector biquads running (`0x1f2d0–0x1f2ec`).

For a standalone test with plain unattenuated samples, inverse-volume multiplier 1 isolates the AudioSense algorithm. To reproduce a chosen playback volume, apply its master attenuation ahead of PrePP and send the matching inverse multiplier and step. At step 23 or higher the stock output gain is unity. An isolated QEMU replay with steady tones on FL, FR, FC and SL measured +3.00 dB on all four channels with step 6 and 0.00 dB with step 24. At step 6, the respective one-second RMS gain was about +1.28, +2.48, +2.95 and +3.00 dB during seconds 1–4.

## PureVoice signal and control path

The center index is 2 in the stock configuration at `0x23180` and `0x1e43c`. The call at `0x2165c` invokes VOC processing at `0x1e7e0`. It operates on 256-frame blocks. When enabled, it combines a center signal FFT-derived lag statistic with the ratio of mean absolute center amplitude to mean absolute noncenter amplitude (`0x1e6f8`, `0x1ec88–0x1edac`). The noncenter sum has a stock weight of 0.05. In the center analysis the inverse-volume factor is applied before spectral processing. The raw signal absolute-level ratio is measured separately.

The center channel is split at the configured 100 Hz and 10 kHz points. `0x1d518` supplies three bands to the center update at `0x1ef40–0x1efd8`. The routine multiplies the middle band by the smoothed adaptive gain, sums the three bands, and applies matching all-pass sections to the other channels to preserve crossover phase relationships. The center gain uses a per-block coefficient of 0.399501, followed by a per-sample second-order smoother configured with a 2.65 ms time parameter. ARM `0x1e464` loads 2.65 into `s0` for the call at `0x1e4b8`. The coefficient calculation is at `0x135b0`, and the sample recurrence is at `0x1ee00–0x1ee70`. The call sequence uses native signal processing without an external speech model.

The unclamped gain at `0x1ecd4–0x1edac` is `1 + 12 × balance × spectral_gate × activity_gate`. The balance term is `clamp(tanh(2 × (noncenter_level + 0.00001) / (center_level + 0.00001)), 0.00001, 1)`. The spectral term is `(1 − tanh(13 × m − 3.3))/2`. The statistic `m` is the minimum of a normalized squared-difference sequence across indices 61–511 (`0x1ec0c–0x1ec84`). The activity term is `tanh(4 × lag_zero/smoothed_lag_zero)`. The lag computation transforms 1024 center-history samples and a zero-padded reverse of the first 512 samples, multiplies their complex spectra, and transforms back. Running sums of squared samples supply the two energy terms. The code divides each squared difference in the analyzed range by its running mean plus `10⁻⁶`. This periodicity measure distinguishes harmonic content from uncorrelated noise. The thresholds below cap the resulting gain before the smoother.

The volume cap is selected using `−20*log10(inverse_volume)` at `0x1edb0–0x1edc8`. The embedded thresholds and gain caps live at `0x29030–0x29040`. `0x1edcc–0x1edfc` and `0x1f14c–0x1f1e8` enforce them. The upper limits are approximately +6, +3 and 0 dB. With the default volume curve, the breakpoint values correspond closely to steps 16 and 24. The threshold calculation uses floating-point operations and the volume table’s approximate exponential scale, so derived boundary steps can round slightly across a direct numerical comparison.

| Effective volume | Native linear gain range on the center middle band |
|---|---|
| Below −24 dB | 1 to 1.99526 |
| −24 dB to below −8 dB | 1 to 1.41254 |
| −8 dB or above | 1 |

A compensation of 1.0 means effective volume 0 dB and selects the unity gain bound for this adaptive boost. VOC can still change filter phase. An offline replay at step 12 (inverse-volume multiplier about 42.17) measured +6.002 dB center RMS with a 715 Hz sine at amplitude 0.0025. FL and FR carried 491 Hz and 633 Hz sines at 0.0025 and 0.002, respectively, and showed 0.000 dB steady RMS change. The same three-second fixture measured +1.452 dB center RMS at step 18 and +0.002 dB at step 27. An amplitude-modulated 22-harmonic center signal yielded +5.22 dB at step 12, while uncorrelated center noise yielded about +0.002 dB. Those results exercise the genuine processor on controlled inputs. They do not predict the gain on dialogue in a particular soundtrack.

## Evidence

| Input | SHA-256 |
|---|---|
| MK2 product archive `Jblbar_1300MK2_conf.tar.gz` | `bc1c836279d518e3993d9b59fae6cbc6ad246df9edcc2f79cf30474669481e67` |
| `alsa-harmanprepp/libharman_dsp_prepp.so` inside the product archive | `14ed79fd3eb80234923d158bc44e56ade9fc6bab8bcb95437af4120552aca979` |
| `usr/lib/alsa-lib/libasound_module_pcm_hmprepp.so` | `94023bea6c3292dd8371ec17d6428582416f5db43fb684f4d9bb2bf13273ce6b` |
| `usr/lib/libplatform_hal.so` | `695912eddfdb4f292bd7a3823646eb00f692ad3742585b7185627d6e34c2546e` |

These are little-endian ARM ELF32 shared objects. Their executable VAs are file offsets, and file-backed writable data uses a VA 0x10000 above its file offset. Fresh private IDA 9.3/Hex-Rays databases, original instructions and targeted Capstone checks are in `/tmp/jbl-mk2controls.z9rYie`. The decoder and multiplier paths above were verified against original ARM instructions where decompiler prototypes lost floating-point arguments. The synthetic checks used privately copied runtime libraries and `replay/voice_cap.py`, `replay/voice_sweep.py`, and `replay/longer.py` under that scratch directory. The QEMU child ran in a network-isolated namespace. The evidence covers the shipped embedded tuning. Runtime overrides or processing in the downstream `hmpp_hw` and amplifier are outside this trace.
