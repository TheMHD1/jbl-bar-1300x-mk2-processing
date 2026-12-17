# Original PureVoice versus MK2 Voice

> Historical lab notes: some analysis scripts, databases, logs and result files referenced below are intentionally omitted from this public repository.


The original Bar 1300X PureVoice and the MK2 PrePP vocal core share the same basic design. Both detect periodic content in the center channel, request a gain for the middle band, and smooth the gain across blocks and samples. They have different crossover frequencies, activity scaling, and gain controls. Using both in series can increase dialogue gain and changes phase even when the measured gain is close to unity.

## Stock signal path

- The original `hmvoc` ALSA adapter negotiates S32_LE and passes the bit width, input and output channel counts, work mode `1`, and sample rate to `InitEffect_Voc` at adapter VA `0x274c`. It sends the PureVoice selection through `0x10010050` and a float volume compensation through `0x10010130`. For nonzero mixer values, the callback computes `10^((max − raw) × 0.1 / 20)`. The stock worker gives ALSA its previous result before processing the current transfer. A 256-frame transfer would add 5.33 ms at 48 kHz. The stock transfer size and end-to-end latency on the bar were not measured.
- Original `Process_Voc` at VA `0x10bb8` processes chunks of at most 256 frames. `Voc_calcModule` at `0x13dbc` reads center slot 2 and uses the shipped 200 Hz and 7 kHz split. The normalized squared-difference minimum from the 1024-sample history enters `1 + 1.2 × (1 − tanh(13m − 3.3)) / 2 × tanh(4 × activity_ratio)`. This gives the adaptive middle-band multiplier a theoretical upper bound of `2.2` (+6.85 dB). It describes the gain request within that band. The original enable switch selects dry or wet output through a crossfade.
- The MK2 voice core in `libharman_dsp_prepp.so` instead uses 100 Hz and 10 kHz crossovers, a multiplier of `12`, a center-versus-noncenter balance gate, and volume-dependent gain ceilings of approximately +6, +3, or 0 dB before smoothing. The periodicity gate and block smoothing coefficient (`0.399501`) match the original. The MK2 firmware also ships a hash-identical copy of the legacy `libharman_voc.so`, alongside its distinct embedded PrePP voice implementation. [MK2 tuning trace](../controls.md)

The function and parameter addresses, input hashes, and format are in the `label manifest`.

## Annotated analysis databases

- **Ghidra 12.1.4.** Open the local project and select `libharman_voc.so` or `libasound_module_pcm_hmvoc.so` in the project tree. Keep the project's `.gpr` file and `.rep` directory together. Ghidra mapped both files at image base `0x10000`, so add `0x10000` to the ELF virtual addresses in the manifest. `Original-PureVoice.gpr`
- **IDA Pro 9.3 with Hex-Rays ARM.** Open the two `.i64` files directly. The IDA addresses agree with the ELF virtual addresses in the manifest. `libharman_voc.i64` `libasound_module_pcm_hmvoc.i64`

The databases use the exact original 25.52.31.80.00 ELF inputs identified above. The annotations preserve the original exports and record the PCM ABI, control parameters, gain state, and one-transfer queue. Start with `Process_Voc` for block handling or `dsp_voc_thread` for staging and queue order. Each tool keeps its own verified decompiler locals for those routines. The API signatures use the traced ARM calling convention. The offline DSP replay used the same public API.

The included annotation scripts accept `labels.json` and an `apply` or `verify` mode. In Ghidra run `ApplyPureVoice.java` as a headless post-script with `-process -noanalysis -readOnly` for verification. In IDA run `ida_apply.py` with the manifest path and `verify` on each saved database. Both engines were run in network-isolated Bubblewrap namespaces with the firmware inputs mounted read-only. I reopened both programs in each engine and verified the original input hashes, names, comments, parameter types, and decompiler locals. `Ghidra annotation script` `IDA annotation script`

## Reproduction

From this directory in the supplied lab workspace, run `python3 replay.py > /tmp/jbl-voice-results.json`. The replay needs NumPy, Bubblewrap, QEMU ARM user mode, the ARM cross-compiler and linker, the original extracted libraries, and the lab toolchain and MK2 runtime. It builds private copies of the original driver and the current `mix.c` from source. It verifies the audio library and original adapter hashes, and records the hashes of the exact runtime and input sources used. `Replay` [Original library driver](probe.c) `Full results`

The run uses 48 kHz, 256-frame blocks, six-channel interleaved float input, and three seconds per level fixture. The original library takes S32_LE, so the driver converts the input to 16-channel S32_LE with center at slot 2 and leaves unused channels silent. The original arm calls use the traced stock ABI and controls. The measured MK2 branch is `mix voice STEP 6` with its current pre-detector attenuation emulation and linked lookahead limiter. In the tandem test, the MK2 output feeds the original library. Both stages use the same nominal attenuation at each table row, and the crossed test holds MK2 fixed at step 12. The original values are emulated attenuation points, independent of the original bar’s displayed volume mapping. The RMS measurements use the final two seconds.

The original stock library bytes are unchanged. The QEMU driver emulates two ARM virtual-counter reads used to time FFTW planning. The substitute clock can change which FFTW plan is selected under emulation. The original ALSA adapter was traced statically, and the replay drives its DSP child directly. The test therefore excludes the ALSA transfer queue, hardware tuning and acoustic responses, and the original bar’s physical speaker layout.

## Center gain

All periodic fixtures use a 715 Hz center tone and independent 491 Hz and 633 Hz front tones. The quiet, louder, and hot center peaks are `0.0025`, `0.025`, and `0.10` of full scale. The two lower-level fixtures keep the front peaks at `0.0025` and `0.002`. The hot fixture raises them to `0.08` and `0.064`. The harmonic fixture uses a 175 Hz fundamental with 22 harmonics and 4 Hz amplitude modulation. It and the seeded white noise have the same center RMS as the quiet tone.

| Fixture | MK2 step | Original PureVoice | MK2 Voice | Tandem | Added after MK2 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Quiet periodic | 12 | +0.007 dB | +0.035 dB | +0.043 dB | +0.007 dB |
| Louder periodic | 12 | +0.760 dB | +0.537 dB | +1.392 dB | +0.855 dB |
| Hot periodic | 12 | +5.944 dB | +6.002 dB | +12.813 dB | +6.811 dB |
| Hot periodic | 18 | +5.944 dB | +3.003 dB | +9.706 dB | +6.703 dB |
| Hot periodic | 27 | +5.944 dB | +0.002 dB | +5.946 dB | +5.944 dB |
| Hot periodic | 32 | +5.944 dB | +0.002 dB | +5.946 dB | +5.944 dB |
| Harmonic | 12 | +0.001 dB | +0.043 dB | +0.044 dB | +0.001 dB |
| White noise | 12 | −0.002 dB | +0.001 dB | −0.001 dB | −0.002 dB |

For the hot tone at step 12, the sample peak rose from `0.199584` after MK2 to `0.437227` after both stages. The perturbation survives the source limiter because the measured MK2 output remains below its `0.79` peak threshold and the original stage follows it. The larger second-stage gain on this fixture shows that the original detector responds to the already boosted input. With MK2 fixed at step 12, sweeping the original emulated attenuation between −32.5 and 0 dB changed the hot tandem gain by only 0.00001 dB. These are deliberately repeatable signal cases. Speech gain varies with its level, periodicity, and balance against the other channels.

## Phase and delay

Both enabled libraries emitted a digital impulse response at the input sample. At 48 kHz, the largest center-impulse sample was +1 sample for original PureVoice, +2 for MK2 Voice, and +5 for tandem. With original PureVoice off, the response was dry and peaked at the input sample.

| Center frequency | Original phase | MK2 phase | Tandem phase |
| ---: | ---: | ---: | ---: |
| 100 Hz | −86.76° | +178.62° | +91.86° |
| 200 Hz | +177.85° | +83.86° | −98.30° |
| 715 Hz | +31.08° | +12.89° | +43.97° |
| 1 kHz | +11.15° | +2.36° | +13.51° |
| 7 kHz | −177.85° | −112.14° | +70.01° |
| 10 kHz | +114.70° | −178.62° | −63.92° |

The measured tandem phase matches the sum of the individual stages modulo 360° to within 0.02°. Each processor’s center and front use matching phase sections, with measured center-versus-front phase differences below 0.03° at the tested frequencies for these low-activity impulses. At 715 Hz, center group delay was 12.020 samples in the original and 6.165 in MK2, adding to 18.185 samples in tandem. The tandem delay is 345.790 samples at 100 Hz and 6.520 samples at 7 kHz. A parallel dry or bypass path would require frequency-dependent alignment as well as matching its queue delay. The MK2 runner also waits for one 256-frame lookahead block in a streaming use of `mix.c`, independent of the aligned samples emitted to the output file. The original ALSA transfer queue adds a separate delay in production.

## Profile choice

Use one voice stage by default. To hear the source-side MK2 Voice in isolation, turn off the original bar’s PureVoice when auditioning a Voice-enabled source profile. To retain the bar’s PureVoice and add only source-side rear detail, choose a profile that leaves the source-side Voice off. The source-side limiter runs before the original bar and cannot constrain later native-stage gain. If tandem is intentional, measure processed peaks with dialogue-rich content at the planned gains and leave downstream headroom. The stock and MK2 gain limits describe adaptive band multipliers, so their dB sum gives a nominal band-gain ceiling rather than a test result or sample-level peak bound.
