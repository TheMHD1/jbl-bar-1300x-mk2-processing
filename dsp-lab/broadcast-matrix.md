# JBL Bar 1300 Mk2 native Broadcast matrix

Firmware 26.33.11.83.00, product archive `Jblbar_1300MK2_conf.tar.gz`, member `./alsa_harmanpp/libharman_dsp.so`. SHA-256 `83cf653fd92800a5ae71b364559a744dfbea82ee13d1427eb8020535d7441149`. Addresses below refer to this ARM32 ELF unless a different binary is named.

## Undocked mode and weights

The postprocessor dispatch at `0x3bec8` handles command 109 only in normal DSP mode 0, EQ mode 7 and the undocked state. `dsp-client` `prepare_sod_broadcast_eq` at `0x551c8` maps the UI's Mono and Stereo values 1 and 2 to postprocessor submodes 0 and 1. In the postprocessor the mono loop starts at `0x3c478`, with its mixer instance list at `0x165cb0`. Stereo assignments start at `0x3ca20`. The call at `0x21534` forwards the selected input index and a floating-point dB value in `s0` to the mixer callback.

| Postprocessor submode and mixer group | Input 0 | Input 1 | Each remaining input |
|---|---:|---:|---:|
| Mono, all eight instances 156–163 | −6 dB | −6 dB | −100 dB |
| Stereo, even instances 156/158/160/162 | 0 dB | −100 dB | −100 dB |
| Stereo, odd instances 157/159/161/163 | −100 dB | 0 dB | −100 dB |

The remaining inputs retain the values supplied by the undocked EQ 7 table. The two undocked subwoofer variants have matching records at tuning bases `0x1f9830` and `0x20edd0`, plus `0x85ec`, then the instance offset below. The records contain a four-byte header with input count in byte 2, then one float32 dB value per input. Stock undocked EQ 7 loads the stereo weights. Command 109 overrides the first two values only. Initializer `0x1e4ac` and setter `0x1e5b0` both use `powf(10.0f, dB * 0.05f)`. The resulting float32 weights are `0.5011872053146362`, `1.0` and `9.999999747378752e-06` for −6, 0 and −100 dB respectively. Stereo crossfeed is therefore finite.

## Graph connection points

The graph table at `0x1654c8` assigns all eight instances to type 6. The processing schedule at `0x37d2c` passes these ordered signal-buffer indices to the mixers. Each first pair is the postprocessor's current front left and right bus. The values at this graph point depend on processing ahead of the mixer, including the mode-specific source and TV/HDMI upmix settings.

| Instance | Tuning record offset | Ordered input buffer indices | Result buffer index |
|---:|---:|---|---:|
| 156 | `0x1794` | 0, 1, 32 | 32 |
| 157 | `0x17a4` | 0, 1, 33 | 33 |
| 158 | `0x17b4` | 0, 1, 6, 8 | 24 |
| 159 | `0x17c8` | 0, 1, 7, 9 | 25 |
| 160 | `0x17dc` | 0, 1, 6, 8, 10 | 26 |
| 161 | `0x17f4` | 0, 1, 7, 9, 11 | 27 |
| 162 | `0x180c` | 0, 1, 8, 10 | 28 |
| 163 | `0x1820` | 0, 1, 9, 11 | 29 |

These are internal buffer indices. Gain module 172 takes the mixer results in buffer order `24,25,26,27,28,29,32,33` and places them in buffers 0–7. After intermediate processing, module 182 maps buffers 0–7 to buffers `40,44,41,45,42,46,43,47`, corresponding to 32-channel PCM output slots `24,28,25,29,26,30,27,31`. The product `asound-product.conf` certification route labels these slots as the left and right wireless outputs. The complete per-source downmix and physical driver mapping remain unverified. A standalone rendition of a multichannel soundtrack needs the upstream stereo fold-down to reproduce the soundbar's own inputs to this stage.

## Isolated replay

The type-6 function table at `0x1a8a58` identifies `0x1e518` as its process callback. In ARM state it accepts `r0` pointing to `{ int32_t input_count; int32_t bypass; float weights[input_count]; }`, `r1` pointing to an array of `input_count` planar float pointers followed by the output pointer, and `r2` containing the frame count. Disable bypass for summing. With bypass disabled, the subroutine starts each output sample at zero and executes `vfma.f32` in input order. This branch uses the supplied state and buffers directly. It has no speaker tuning, external calls or device dependency. Bypass branches to the firmware's copy helper and copies the first input.

An offline Cortex-A15 QEMU probe executed the unmodified instructions at `0x1e518` with five independent float impulses and the decoded gain words. It measured mono `[0.5011872053, 0.5011872053, 0.00000999999975, 0.00000999999975, 0.00000999999975]`, Stereo left `[1, 0.00000999999975, 0.00000999999975, 0.00000999999975, 0.00000999999975]`, and Stereo right with the first two coefficients exchanged. This verifies the isolated mixing stage on synthetic inputs. It leaves upstream downmix, downstream tuning, and live wireless playback outside the measurement.
