# Quiet effects in decoded 7.1

> Historical lab notes: some analysis scripts, databases, logs and result files referenced below are intentionally omitted from this public repository.


**Why this change matters.** In an earlier Surround Plus replay, a loud side effect reduced the detail lift on the back pair, even with a quiet effect in those channels. The first design shared a single detector across all four surrounds. The updated [mixer](../mix.c) keeps the original common gain and adds a [pair check](../pair_detail.h) for an eight-channel Surround Plus output.

## Signal handling

- The input is the 7.1 output of Flex after any height fold. The channel order is FL, FR, FC, LFE, BL, BR, SL, SR.
- Two additional MK2 AudioSense instances receive the back and side pairs with the common lift factored out. Each pair uses identical detector input weights. No audio channels are swapped in the rendered signal.
- A pair must be quieter by more than 12 dB in both the current block and the smoothed power estimates. The transition finishes at 24 dB. A 200 ms rise and 40 ms release avoid a sudden boost when effects pan. Left and right share one gain. These are local listening choices.
- The gain is limited to what the individual detector still requests above the existing gain, with at most 1.5 dB additional lift. The usual 2 kHz clarity filter, 180 Hz cut and common peak limiter follow. The change cannot create a missing rear program. At the no-boost volume reference there is no extra lift.
- All 5.1 outputs, other modes and the passthrough EQ meter retain their previous treatment. The feature has no radio settings or driver controls. A logical channel has no guaranteed one-to-one relationship to a physical driver.

## Controlled results

`Replay script` · `Numeric results` · `Initial source` · `Full regression` · `Earlier 55 cases` · `Updated 55 cases`

All level references in this test are simulated. Each run uses 48 kHz PCM, interleaved float input and both the previous and revised ARM executables. No test in this directory opens a physical speaker.

| Signal | Change compared with the previous mix |
|---|---|
| Loud sides and much quieter back effects at level reference 6 | Both backs +1.50 dB. Other six channels identical. |
| Same comparison with 7.1.2 and 7.1.4 input | Both backs +1.50 dB after height folding. Independent replay of the 7.1.4 example with the older system libraries also matched. |
| Loud side on one side, silent opposite back | Quiet back +1.50 dB. Silent back stayed silent. |
| Both pairs at comparable levels, all quiet or reference 24 | All eight channels identical. |
| Loud backs in the measured Flex layout | The sides receive some back energy in this geometry and remained within the threshold. All channels identical. |
| Short side burst followed by a louder back effect | The additional gain rose during the burst and returned to 0 dB before the final window. |

The `instruction count` on the Cortex-A7 guest was approximately 204.3 million instructions per audio second for 7.1 Surround Plus, compared with 159.2 million in the `previous build`. The six-channel version measured 138.0 million. Peak measured program break growth for the eight-channel version was 2,616 KiB. The guest count cannot establish real-time performance or free capacity on a physical JBL motherboard.

To repeat the isolated comparison locally, keep the baseline `mix-v5` under both guest runtime directories and run the following from `dsp-lab`.

```bash
OPENBLAS_NUM_THREADS=1 python3 -B pairs/measure.py
OPENBLAS_NUM_THREADS=1 python3 -B budget/measure.py --profile surround-plus
```

The Ugoos checks use `private synthetic pipes` and `the complete video and audio path` with an idle player. They measure sustained compute rates under these conditions. Network load, a different title and decoding load can still affect playback.
