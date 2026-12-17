# JBL Bar 1300X MK2 preprocessor ABI

Verified on the product `alsa-harmanprepp/libharman_dsp_prepp.so` from MK2 build 26.33.11.83.00. An offline ARM test initialized the shipped preprocessor, processed synthetic audio and destroyed the instance under QEMU.

## Direct call sequence

```c
#include <stdint.h>

struct hm_prepp_pcm {
    uint32_t sample_rate;
    uint32_t format;
    uint32_t channels;
};

void *hm_dsp_prepp_init(const struct hm_prepp_pcm *input,
                      const struct hm_prepp_pcm *output,
                      uint32_t mode);

int hm_dsp_prepp_process(void *context, int32_t *input, int32_t *output,
                        uint32_t frames);

void hm_dsp_prepp_deinit(void *context);
```

Use descriptors `{48000, 1, 16}` for both input and output and pass `0` for the third argument. A null return from init indicates failure. The MK2 ALSA caller uses its configured `mode` value for the third word, even though an internal string calls it a product ID. The product's `hmprepp` block stores `machine 28` separately. The exact factory call is `hm_dsp_prepp_init(&input_spec, &output_spec, 0)`.

Audio buffers are separate flat, frame-interleaved **signed 32-bit little-endian** arrays with 16 samples per frame and a stride of 64 bytes between frames. For frame `f` and logical slot `c`, use `buffer[16 * f + c]`. Pass the frame count in r3. The preprocessor's format enum is `0 = S16_LE`, `1 = S32_LE`, `2 = FLOAT`. The ALSA call uses integer format 1 regardless of the surrounding ALSA enum and is the verified path. Init checks 16 channels independently for both descriptors. Use the same rate on the two sides. Stock ALSA targets 48 kHz. Both sides at 44.1 kHz also initialized and processed a signal in the probe.

A call takes a context plus one input and one output pointer. Preserve the context across calls for delay and filter state. The process wrapper returns an internal status which was zero on each successful call. The factory ALSA thunk discards that return value. Write the requested number of frames from the output buffer. The outer adapter accepts a 64-frame transfer. Its inner PrePP graph and the isolated VOC, AudioSense and Flex calls in the player work in 256-frame blocks. The 240-frame impulse delay below belongs to the full vendor wrapper. Calls with 63, 64 and 128 frames produced audio at 48 kHz in the probe. A one-sample impulse in input slot 0 first appeared at output frame 240, or 5 ms, with default 48 kHz settings. The first three calls of 64 frames returned zero audio. Preserve a zero tail for transients and align measured outputs for comparison.

The product's decoder and ALSA comments document a 16-slot logical order of FL, FR, FC, LFE, FLW, FRW, SL, SR, FLC, FRC, RL, RR, TFL, TFR, TRL, TRR. The same comments label the certification and Spatial-Fi routes. For an offline stereo input put left and right in slots 0 and 1 and zero-fill the other 14. Treat output as 16 logical channels until the selected renderer configuration or a channel probe establishes the intended fold-down. The later MK2 postprocessor expands 16 to 32 before hardware output.

## Offline dependencies and defaults

The binary is ELF32 ARM hard-float, ARMv7 application profile, with VFPv4 and NEON. Use the shipped ARM dynamic loader and runtime from the MK2 root tree. The preprocessor links `libflex_rendering.so.2`, whose shipped real file is `system-root/usr/lib/libflex_rendering.so.2.0.1`, and the ARM libraries for C++, libc, libgcc, libm, pthread and rt. A QEMU command of the form below ran the private probe with both original DSP inputs.

```sh
qemu-arm -cpu cortex-a15 -L "$mk2_sysroot" \
  -E "LD_LIBRARY_PATH=$probe_libdir:$mk2_sysroot/lib:$mk2_sysroot/usr/lib" \
  ./probe
```

The direct default call required no ALSA plugin instance or user DSP state. The library contains the string `/data/misc/harman/prepp.bin` as a pointer in its internal configuration table. The firmware root archive contains no file by that name and the default probe's syscall trace shows no access to it. The test therefore exercised the shipped compiled defaults, logging DSP v1202, working mode 0, 48 kHz and 32-bit PCM in and out, 16 input and output channels, and EQ mode 0. These are preprocessor defaults. Reproducing a specific listening mode requires separately tracing the live parameter values set by ALSA and the DSP client.

## Instruction evidence

| Evidence | Address in the shipped ELF |
|---|---|
| ALSA prepares both three-word descriptors, passes format 1 and calls init | Plugin `0x69d0`–`0x6a78` |
| ALSA passes the stored context, input, output and frame count in r0–r3 | Plugin `0x69a8`–`0x69b8` |
| ALSA transfer forms the flat buffers from channel areas and saves the frame count | Plugin `0x9268` onward, delegate `0x797c`–`0x7988` |
| Format names and translation, input/output validation, exported process dispatch | Preprocessor `0x770c`, `0x7758`, `0x77c8`, `0x7948` |
| Native 64-frame block and underlying processing | Preprocessor `0x25ac`–`0x25b4`, `0x4480`, `0x2520` |
| Bundled renderer table and constructor | Preprocessor `0x3b9b0`, `0x20d04`. The constructor passes the table and a literal zero onward at `0x20d4c`. |

IDA 9.3 Hex-Rays on private copies located the wrappers and virtual functions. The disassembly established the forwarded registers because Hex-Rays showed only one process argument at the exported tail call. The checked executable segments in both DSP and ALSA files use identical virtual addresses and file offsets. The QEMU probe used synthetic PCM and the original dependencies. It did not measure a soundbar.

| Input | SHA-256 |
|---|---|
| `libharman_dsp_prepp.so` | `14ed79fd3eb80234923d158bc44e56ade9fc6bab8bcb95437af4120552aca979` |
| `libasound_module_pcm_hmprepp.so` | `94023bea6c3292dd8371ec17d6428582416f5db43fb684f4d9bb2bf13273ce6b` |
| `libflex_rendering.so.2.0.1` | `175db43795b277fd054ff5b4a4565f98528b83cbac289085da1d9597de2f683c` |
