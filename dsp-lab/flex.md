# JBL MK2 Flex rendering offline

The MK2 ships a geometry-based renderer in `system-root/usr/lib/libflex_rendering.so.2.0.1`. The actual ARM library rendered synthetic PCM offline under sandboxed QEMU. Its **mode 1** pans existing surround channels among declared speaker azimuths. With five outputs placed at the standard front angles, stereo input stays on the front left and right. Extra output slots alone do not widen the listening area or turn stereo into surround. **Mode 2** folds a 16-slot stream to two outputs using fixed coefficients. It works without measured room geometry, although the two supplied azimuths determine the left/right order. Neither experiment measures physical coverage.

## Direct renderer calls

[flex-example.c](flex-example.c) declares the ABI and runs deterministic tests for both modes. The call order is `FlexRenderer_newModule()`, `FlexRenderer_initModule(&group, 256, context)`, `FlexRenderer_calcModule(inputs, outputs, context)` for each audio block, then `FlexRenderer_endModule(context)`. Initialization returns zero on success. Confirm the resolved mode and the valid output count using their getters because the initializer can fall back. In the tested calls, mode 1's process return was the number of active output slots and mode 2 returned zero. In both cases, fill all 16 pointer slots on both sides with separate, nonoverlapping arrays of 256 normalized IEEE float32 samples each. This is planar floating-point PCM. The outer preprocessor instead accepts interleaved S32_LE and buffers internally. Its Flex call uses 256-frame planar blocks even though the outer engine has a 64-frame block. The direct Flex ABI has no sample-rate argument. The integrated test used 48 kHz.

The group is 1,732 bytes. Three little-endian `uint32_t` words give version **2**, mode and device count, followed by up to ten 172-byte device records. The fields required by these examples are device ID at byte 0, product ID at byte 4, float azimuth in degrees at byte 32, channel count at byte 40, and up to sixteen `{uint32_t channel_type, uint32_t output_slot}` pairs from byte 44. The rest is zero-initialized in the examples. Use unique output slots from 0 through 15 and finite, distinct azimuths. Product ID 28 passes the library's supported full-range table. Each example uses channel type 2 for one virtual output per record so the renderer uses the entered azimuth without the offsets used for other channel types. These are synthetic records rather than device discovery data. Construct a fresh renderer for each layout and keep configuration and processing calls serialized.

| Requested mode | Verified behavior |
|---|---|
| 0 | With version 2 and zero devices, copied all 16 incoming planes exactly. |
| 1 | VBAP with at least three horizontal virtual outputs. Tested at three, four and five outputs. A configuration with too few horizontal outputs can fall back to stereo mode. The 5-output example has no height or subwoofer destinations. |
| 2 | Fixed stereo fold, configured with exactly two device records and one full-range output per device in the example. |
| 3 | Firmware's separate dynamic downmix branch requires two records, controller product ID 39 and one of the enumerated output layouts. This branch was read statically and was outside the replay. |

## Channel map and headroom

The 16 input indices parallel the firmware's logical route labels. The C example uses mode 2 output slots 0 and 1 for stereo, and mode 1 slots 0, 1, 2, 6 and 7 for FL, FR, FC, SL and SR. The mode 1 azimuths in that order are −30°, +30°, 0°, −110°, +110°. Unused destination slots are zero in the direct examples. Selected coefficients below were measured using a separate 0.125-amplitude impulse in each populated input, with each source assigned a distinct frame.

| Input slots | Fixed stereo before the example's LFE mute | Five-output layout |
|---|---|---|
| 0 FL, 1 FR | Corresponding side ×1 | Corresponding front ×1 |
| 2 FC | Both ×0.707107 | FC ×1 |
| 3 LFE | Both ×0.5 | No contribution |
| 4 FLW, 5 FRW | No contribution | Same-side front ×0.879222 and side ×0.476412 |
| 6 SL, 7 SR | Corresponding side ×0.707107 | Same-side front ×0.367323 and side ×0.930094 |
| 8 FLC, 9 FRC | No contribution | Same-side surround ×0.986399 and opposite surround ×0.164369 |
| 10 RL, 11 RR | Corresponding side ×0.5 | Same-side surround ×0.906308 and opposite surround ×0.422618 |
| 12 TFL, 13 TFR | Corresponding side ×0.707107 | No contribution with this layout |
| 14 TRL, 15 TRR | Corresponding side ×0.5 | No contribution with this layout |

The example zeros input slot 3 in both modes to suppress LFE. It measures each output row's sum of absolute gains to bound coherent peaks for inputs within ±1. The scale is applied uniformly before rendering, without changing the channel balance.

| Layout | Largest measured sum of absolute gains | Input multiplier for a 0.98 sample peak | Measured coherent peak |
|---|---:|---:|---:|
| Mode 2, two outputs | 4.1213207 | 0.2377878 | 0.9799998 |
| Mode 1, five outputs | 3.8861997 | 0.2521744 | 0.9800000 |

Those multipliers apply to these layouts with LFE muted and bound sample peaks for this stage. Intersample peaks and downstream gain stages require separate verification. The conservative scale leaves room for simultaneous surround material. With stereo-only material, the two front rows use unity gains before scaling.

## Integration and defaults

The default `libharman_dsp_prepp.so` constructor allocates a zeroed Flex instance and does not load speaker locations. Its processing branch calls the renderer only when the Flex mode flag is nonzero. The ALSA wrapper similarly checks group state and Flex mode before building the geometry payload. Mode 1 uses built-in source-channel angles and the output angles supplied in the group record, preprocessing the latter with `layout_update`. These are rendering inputs. They do not measure the audience or obtain locations from the audio.

The integrated MK2 preprocessor accepted the same five-output geometry under QEMU using the stock parameter writer's schema. Command `0x62` takes the full 1,732-byte group as 433 payload words. With the MK2's two header words and XOR trailer from [controls.md](controls.md), the total is 436 words and the first header word is `0x000621b0`. The test logged `flexRenderMode:1 outputValidCh:5`. An input slot-10 impulse produced output in slots 6 and 7. **Integrated PrePP also emitted slot-3 bass** with a zero slot-3 input, through processing around Flex. Use the direct example when the output needs to exclude LFE. Do not apply the direct-stage headroom numbers to the integrated result.

## Reproduce the reference check

Run from the lab directory with the established ARM hard-float toolchain and the MK2 runtime. The example links direct to `libflex_rendering.so.2` and uses no PCM devices, system controls or music.

```sh
tc="$PWD/toolchain/usr/arm-linux-gnueabihf"
arm-linux-gnueabi-gcc -std=gnu11 -nostdinc \
  -isystem "$(arm-linux-gnueabi-gcc -print-file-name=include)" -isystem "$tc/include" \
  -Wall -Wextra -Werror -mfpu=neon-vfpv4 -mfloat-abi=hard -march=armv7-a \
  -marm -O2 -fno-pie -fno-stack-protector -c flex-example.c -o flex-example.o
arm-linux-gnueabi-ld -o runtime/flex-example --dynamic-linker=/lib/ld-linux-armhf.so.3 \
  -rpath-link "$PWD/runtime" "$tc/lib/crt1.o" "$tc/lib/crti.o" flex-example.o \
  runtime/libflex_rendering.so.2 runtime/libm.so.6 runtime/libc.so.6 "$tc/lib/crtn.o"
BIN=flex-example ./exec.sh
```

Both reference modes passed on private copies with the pinned Flex SHA-256 `175db43795b277fd054ff5b4a4565f98528b83cbac289085da1d9597de2f683c`. IDA 9.3 and ARM disassembly identified the initializer at `0x12dc`, mode checker at `0x11e0`, frame processor at `0x2478`, and angular adjustment at `0x478c`. The fixed stereo gain table is at `0x737c`. MK2 PrePP calls Flex at `0x21dd8`, and sets the group at `0x22464` with an immediate 256-frame argument. Executable Flex addresses equal their file offsets. The tests establish the digital mapping and scaling using synthetic input. There was no device access or acoustic measurement.
