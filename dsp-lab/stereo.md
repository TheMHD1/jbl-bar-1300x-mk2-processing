# Stereo source adaptor for the MK2 lab

[stereo.h](stereo.h) converts interleaved 48 kHz stereo to six float32 planes in FL, FR, FC, LFE, SL, SR order. It runs before the lab's measured MK2 VOC, SmartDetails and FlexRenderer stages. The adaptor uses newly implemented source steering. It follows the verified MK2 center index and the fixed stereo fold's center coefficient. JBL's stock stereo-to-surround algorithm was outside this work.

## Steering and headroom

- Center steering measures running left and right power and cross power after a 180 Hz high-pass and 4.5 kHz low-pass. The rolling power time constant is 15 ms. Coherence combines phase agreement with a separate balance gate. Signals with weak or negative correlation or a strong left/right level imbalance have little or no center drive. The steering gain engages with a 9 ms time constant and releases with a 45 ms time constant. These are envelope constants, while audio flows without look-ahead.
- The center estimate begins with the mid signal. It reduces contamination from a louder one-sided component using a smoothed estimate of mid-versus-side covariance divided by side power, with a 2% power regularizer and a bounded ±1 coefficient. The resulting same-polarity estimate is a convex blend of left and right. When the samples have opposing signs, it stays between zero and the same-sign mid value. An instantaneous low-support gate preserves a truly one-sided sample even during a steering release.
- The center cap is 0.92 times a fully coherent mono source. For identical inputs at amplitude 0.5, the settled center amplitude is 0.46 and there is zero surround. Each front subtracts (1/\sqrt{2}) times the center. Adding the center back at (1/\sqrt{2}) reconstructs the original stereo fronts, within float rounding, before surround or later DSP. The front pair stays within the original per-frame maximum amplitude. Correlated music can also move to the center. Coherence is insufficient to isolate dialogue from perfectly coincident sounds.
- Surrounds use the stereo difference through a 200 Hz high-pass and 6 kHz low-pass. A 24 ms attack and 120 ms release shape the ambience, while a 2 ms balance estimate reduces spill after a hard-pan transition. Two different all-pass sections, with 37- and 53-sample delay lines, keep the rear signals from forming an exactly inverted pair. The nominal surround gain cap is 0.22. Sustained, fully anti-phase material is limited to a gain of 0.055 before the all-passes and keeps its original fronts. The adaptor initializes no LFE energy.
- With finite input bounded by ±1, the center is bounded by 0.92. The rear stages have conservative sample bounds of 0.836 and 0.8976 from the causal filter impulse-response absolute sums. Flex can sum channels and VOC or SmartDetails can raise gain, so retain the linked limiter after rendering. These are sample bounds. Intersample peaks and acoustic balance require separate measurement.

## Reference integration and first prototype

The deployed [mix.c](mix.c) applies the center estimator for voice, wide and rear-clarity modes on stereo. Standalone SmartDetails and Bass Focus preserve stereo fronts. Room modes feed the original stereo pair to Flex. The following prototype helped establish the routing.

Keep `mix.c`'s existing 6- and 8-channel paths. Immediately after its `eight` declaration, add the following lines in place of the sample-count argument validation and `channels` assignment. The existing fifth-argument check still disallows 8-channel output for a 2-channel input. Upstream must decode original stereo to 48 kHz float32 interleaved PCM while preserving its two channels.

```c
const int two = argc >= 4 && !strcmp(argv[3], "2");
if (argc >= 4 && !eight && !two && strcmp(argv[3], "6")) return 10;
const int channels = two ? 2 : (eight ? 8 : 6);
```

Include `stereo.h` and create `Stereo51 source_stereo = {0};` once before the read loop. After zeroing `original`, validate each input sample as the runner does now. Replace only the current input channel-routing loop with the following branch. It writes the expected VOC center slot 2 and Flex surround slots 6 and 7 before `voice_detail()` runs.

```c
if (two && !mono && !stereo) {
    float *planes[STEREO51_CHANNELS] = {
        original[0], original[1], original[2], original[3], original[6], original[7],
    };
    stereo51_process(&source_stereo, raw, frames, planes);
} else {
    for (size_t i = 0; i < frames; ++i) {
        for (int j = 0; j < channels; ++j) {
            original[eight ? slots[j] : out_slots[j]][i] = raw[channels * i + j];
        }
    }
}
```

The branch keeps stereo source input in FL and FR for the room-mono and room-stereo profiles, so their existing MK2 stereo fold and undocked-matrix gains stay applicable. It adds center and surrounds in the voice, details, clear, wide and cinema-plus profiles. Reuse the state for every block of one stream. Pass the actual frame count of a short final block. The existing initial zero-fill supplies any native-stage padding. Preserve the existing output-frame and limiter logic.

## Reference checks

[stereo_test.c](stereo_test.c) generates all signals. The test passed natively and under ARM hard-float QEMU. It checks exact silence and LFE, exact hard-pan preservation including a mono-to-left transition, mono center gain, a −12 dB pan, no anti-phase center, bounded rear activity, a decorrelated stereo bed, normalized headroom, and bit-identical output with different block divisions. The maximum observed front-fold error was (3 × 10^{-8}).

| Fixture | Measured 715 Hz center amplitude | Measured 491 Hz component in center |
|---|---:|---:|
| 0.28 coherent tone plus independent 0.15 tones on both channels | 0.254793 | 0.070252 |
| Same coherent tone with the 0.15 tone present on left only | 0.254378 | 0.018557 |

The second fixture measures residual one-sided leakage under a common signal. The larger leakage with a bed on both sides reflects what can be separated by the causal, broadband estimate.

```sh
cc -std=c11 -O2 -Wall -Wextra -Werror stereo_test.c -lm -o /tmp/jbl-stereo-test
/tmp/jbl-stereo-test
```

ARM-chain verification used a private copy with the integration above, synthetic input and the pinned local audio libraries. It preserved all 72,013 frames including the short final block, kept slot 3 exactly zero and held the high-level fixture to a 0.79 sample peak. At step 12, `cinema-plus` raised the mixed fixture's center RMS from 0.00169589 with `wide` to 0.00217148, a 2.15 dB increase in this reference comparison. A hard-left input stayed out of FC and the opposite-side outputs. Flex routed part of it to SL from the geometry, even though the input adaptor contributed zero ambient rear audio for that fixture. The patched copy produced byte-identical legacy 6- and 8-channel results against a separately built stock runner. Workspace `mix.c` was read only. Acoustic response and listening preference remain unmeasured.
