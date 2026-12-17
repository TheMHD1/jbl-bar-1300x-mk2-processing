# Optional PCM listening modes

These original source-side effects run on 48 kHz float PCM after the native voice, detail and Flex stages. They process each frame in its current position before the existing linked output limiter. The caller can use its usual 256-frame blocks. Initialize `ComfortState` to zero once per stream and keep it across blocks. Create fresh state after a discontinuity or layout change.

| Layout | Frame order |
|---|---|
| 5.1 | FL, FR, FC, LFE, SL, SR |
| 7.1 | FL, FR, FC, LFE, BL, BR, SL, SR |

Enable any of the three calls independently. If several are enabled, apply the two EQ stages before Night Cinema so its detector follows the adjusted signal.

```c
ComfortState comfort = {0};
/* For each frame s, with channels equal to 6 or 8. */
if (bass_focus)
    comfort_bass_focus(&comfort, s, channels);
if (rear_clarity)
    comfort_rear_clarity(&comfort, s, channels);
if (night_cinema)
    comfort_night_cinema(&comfort, s, channels);
```

## Bass Focus and Rear Clarity

Bass Focus uses a 180 Hz peaking cut of 1.5 dB with Q 1 in FL, FR and the existing surrounds. Rear Clarity uses a 1 dB cut at 180 Hz with Q 1 and a 1.25 dB presence lift at 2 kHz with Q 0.9 in the existing surrounds. Both EQ stages leave FC and LFE unchanged. Each channel has its own filter history. With both enabled the rear cuts add to roughly 2.5 dB at 180 Hz. The EQ uses causal biquads with frequency-dependent phase and zero added buffering.

## Night Cinema

Night Cinema tracks the maximum absolute sample over the active channels, including LFE, with an asymmetric 3 ms rise and 75 ms fall envelope. A soft knee spans 0.14 to 0.22 full scale and centers on 0.18. The output amplitude target has slope 0.42 above the knee, equivalent to `0.18 + 0.42 × (envelope − 0.18)`. Attenuation uses 8 ms attack and 220 ms release time constants. The one gain stays between unity and 0.42 and applies equally to every active channel. This preserves sample-by-sample interchannel level ratios, including stereo balance, and introduces zero added buffering.

With a steady input below the knee and fully recovered gain, quiet passages come through at their original digital level. Short isolated peaks pass to the existing limiter. Longer loud passages receive progressive attenuation, and the gain recovers more slowly after the loud sound ends. The amount of attenuation on actual decodes depends on the signal level entering the PCM stage.

## Verification

Host C11, AddressSanitizer and UndefinedBehaviorSanitizer, and ARM hard-float under QEMU Cortex-A15 passed the same synthetic checks. Run the standalone host test from `dsp-lab`.

```sh
test_dir=$(mktemp -d)
cc -std=c11 -O2 -Wall -Wextra -Werror -pedantic comfort_test.c -lm -o "$test_dir/comfort_test"
"$test_dir/comfort_test"
```

Both layouts showed a 1.50 dB Bass Focus cut at 180 Hz on selected channels. Rear Clarity measured a 0.99 dB cut at 180 Hz and a 1.24 dB lift at 2 kHz. Combined rear attenuation was 2.49 dB at 180 Hz. FC and LFE were sample-identical through both EQ options. A one-channel impulse produced output in that same channel on the current frame.

For Night Cinema a 0.9 full-scale step measured 1 dB of attenuation after 3.50 ms and 3 dB after 9.69 ms, settling at 5.42 dB. After the step returned to 0.05 full scale the gain reached 99% at 934 ms. A 50 Hz LFE tone drove the same gain for LFE and the fronts, with steady gain ripple of 0.0016 dB peak-to-peak. A single-sample impulse on a quiet lead-in retained its original level and position. These are digital results for the isolated stages. Playback through a soundbar and listener preference remain unmeasured.
