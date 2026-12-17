# MK2 dynamic downmix with two destinations

> Historical lab notes: some analysis scripts, databases, logs and result files referenced below are intentionally omitted from this public repository.


For the 1300X listening companion, keep mode 2 when folding to two speakers with LFE muted. Mode 3 preserves the same bed channels as mode 2 to within `0.000007` per matrix coefficient. It gives height feeds about 6 dB less weight and the direct LFE feed 3.01 dB more weight when LFE is supplied. The extra headroom on a height mix comes from that reduction. The tested mode 3 branch selects coefficients by declared speaker layout and uses a fixed, linear mix once the layout is resolved.

## Measured routing

Results are from the original MK2 ARM `libflex_rendering.so.2.0.1` in firmware 26.33.11.83.00. Each isolated synthetic input landed in the current frame. The rows below give linear gains at the unscaled direct renderer output.

| Input | Output destination | Mode 2 | Mode 3 stereo config 1 |
|---|---|---:|---:|
| FL, FR | Corresponding side | 1.000000 | 1.000000 |
| FC | Both | 0.707107 | 0.707100 |
| SL, SR | Corresponding side | 0.707107 | 0.707100 |
| BL, BR | Corresponding side | 0.500000 | 0.500000 |
| TFL, TFR | Corresponding side | 0.707107 | 0.353600 |
| TBL, TBR | Corresponding side | 0.500000 | 0.250000 |
| LFE | Both in the tested two-output layout | 0.500000 | 0.707100 |

The layout dispatcher is within `FlexRenderer_initModule` at `0x12dc`. Mode 3 accepts two records. The first is the controller with product identifier 39 and zero output channels. The second is a supported full-range destination record with product identifier 28 and two horizontal output assignments, FL and FR. The library logs that it excludes the controller from its speaker count and reports `dynamic downmix config:1`. This is a local synthetic description of two output destinations. `FlexRenderer_calcModule` at `0x2478` resolves those outputs by channel types FL and FR. In stereo config 1 it adds the selected inputs with constant weights. The no-subwoofer case sends LFE to both outputs. The code has a separate branch for a declared LFE destination, which is outside the two-output replay.

## Gain and headroom

The maximum row sums below give the peak bound for PCM samples within ±1. A coherent 750 Hz sine at amplitude 0.5 per enabled input produced half that row sum. The multitone checks used alternating input amplitudes across successive 256-frame blocks and matched the same matrix throughout. The output returned to zero on a silent block. The direct renderer permits sample peaks above unity, so the companion's gain budgeting or limiter still governs final PCM headroom.

| Input layout | LFE condition | Maximum row sum mode 2 | Maximum row sum mode 3 |
|---|---|---:|---:|
| 2.0 | Absent | 1.00000 | 1.00000 |
| 5.1(side) | Present | 2.91421 | 3.12130 |
| 5.1(side) | Muted | 2.41421 | 2.41420 |
| 7.1 | Present | 3.41421 | 3.62130 |
| 7.1 | Muted | 2.91421 | 2.91420 |
| 7.1.4 | Present | 4.62132 | 4.22490 |
| 7.1.4 | Muted | 4.12132 | 3.51780 |

At equal front-channel gain, 7.1.4 with LFE muted has about 1.38 dB more worst-case peak headroom in mode 3. With LFE muted and a 5.1 or 7.1 bed, the peak bounds are effectively identical. Muting the discrete LFE input leaves bass already present in the other channels in the mix. These are sample-domain measurements. Program loudness, acoustic bass, in-room coverage and listener preference remain unmeasured. Integrated PrePP can route additional bass through other stages. [Existing Flex trace](../flex.md)

## Reproduce offline

Run the companion lab's pinned ARM runtime and hard-float toolchain, together with `bwrap` and `qemu-arm`.

```sh
./dsp-lab/dynamic-fold/replay.sh
```

The replay copies the MK2 firmware library and the required ARM runtime files to a private temporary directory. It verifies the Flex library SHA-256 `175db43795b277fd054ff5b4a4565f98528b83cbac289085da1d9597de2f683c` and runs Cortex-A15 emulation inside isolated namespaces. The test feeds only synthetic planar PCM, with the lab's 16-slot mapping and 256-frame block size. It checks 2.0, 5.1(side), 7.1 and 7.1.4, both LFE states for multichannel, all supported laid-out input gains, and zero output in the other destination slots. `CHECK mode2=pass mode3=pass` confirms the run. Source frequencies assume 48 kHz, while the direct renderer takes a frame count and no sample-rate argument.
