# JBL audio processing lab

The [listening player](../docs/ARCHITECTURE.md) executes two private ARM32 libraries from the supplied 26.33 MK2 archive on Ugoos. The main bar continues to run the 25.52 product image. [Signal runner](mix.c) · [Voice and details interface](blocks.h) · [Flex geometry](flex.h) · [Owner guide](../docs/INSTALLATION.md)

## What runs where

[Immersive Match](../docs/FIRMWARE-ANALYSIS.md) runs a bounded comparison between the original PureVoice implementation and the MK2 stages while the bar keeps decoding the original soundtrack. It sends the result through the bar's Custom EQ controls. The full stages below are also available as channel-based listening modes.

| Stage | Implementation and evidence |
|---|---|
| Decoding and remux | Private AArch64 FFmpeg for Ugoos. The custom [barpcm audio filter](../control/native-player/af_barpcm.c) sends interleaved float32 audio over one anonymous local socket pair. Compressed video and selected supported captions stay in the mux path. |
| Original PureVoice | Original ARM user-space `libharman_voc.so` and hmvoc ALSA wrapper. [Original replay](original-voice/README.md) establishes its controls, 200 Hz and 7 kHz crossovers, signal dependence, phase and gain. FFTW timer reads required emulation in the offline original test. The normal soundbar runs its stock code. |
| MK2 Voice | The shipped `libharman_dsp_prepp.so` vocal stage works on center channel 2, with 100 Hz and 10 kHz crossovers, periodicity analysis, cross-channel balance and volume-dependent limits. [Details and volume curve](controls.md). |
| SmartDetails | The MK2 AudioSense stage supplies the time-varying gain. This player applies it to full-range channels. The factory path also applies the scalar to LFE. Rear Clarity feeds only surround channels to the detector and applies gain to those channels alone. |
| Surround Plus | One instance of the MK2 preprocessor handles the program and a second detector analyzes just the rendered surrounds with the program gain removed. The surrounds use the larger of the two scalar gains. A separate contour favors 2 kHz over 180 Hz. All outputs still share one limiter. |
| Spatial rendering | The original MK2 [Flex renderer](flex.md) runs with a custom horizontal output geometry. The deployment uses fronts at ±20°, center at 0°, surrounds at ±100° for six-channel output or ±97° with a rear pair at ±147° for eight channels. Tests measured the routing matrix in [geometry.txt](geometry.txt) and `qualify71.log`. These are virtual directions. Acoustic MultiBeam 3.0 and the MK2 physical array are outside this implementation. |
| Room modes | A genuine MK2 Flex stereo fold with its LFE input muted, a 0.62 headroom multiplier and the [measured MK2 Mono and Stereo weights](broadcast-matrix.md). Our mixer writes those two program feeds to SL and SR while retaining front audio. The stock radio and receiver decide the final physical route. Native independent Broadcast, docking policy and Auracast are separate functions. |
| Stereo adaptation | [Stateful common-center estimate](stereo.h) for speech, spatial and rear modes. The [tests](stereo.md) bound hard-pan leakage and check anti-phase, silence and input reconstruction. This is a local algorithm. |
| Dynamics and clarity | [Local DSP](comfort.h) supplies Night Cinema, Rear Clarity and Bass Focus. See [measured transfer and timings](comfort.md) and [bass firmware evidence](bass.md). No MK2 subwoofer calibration, amplifier control or model-specific protection path is used. |
| Physical 1300X | Original HDMI decode and post-processing, EQ, calibration, native level controls and speaker protection. The PC or Ugoos never sends driver slots, filter banks, firmware partitions or amplifier parameters. |

The [independent pair update](pairs/README.md) adds separate MK2 AudioSense measurements for back and side pairs on 7.1 Surround Plus output. The additional lift is limited to 1.5 dB and to the difference between the pair estimate and the gain already applied.

## Signal routing

The signed-integer [whole vendor wrapper](abi.md) has a different interface from the internal float graph. Unmodified whole-graph tests included low-frequency signal creation and processing delay, so only the measured inner stages and the Flex renderer are used here. The player does not substitute a 32-output MK2 ALSA graph on original hardware.

The ARM worker verifies its pinned core signature and 256-frame block layout, redirects library diagnostics away from PCM and drops elevated privileges. The [wrapper](../control/player/mix) checks the installed hashes before invoking the private loader. No copied ARM library is installed globally. The 64-bit filter preserves block timestamps and the last short frame. It supplies one extra block to the mixer before expecting the preceding output. A 256-frame lookahead at 48 kHz requires about 5.33 ms of samples. This is an internal buffering cost, not an end-to-end lipsync measurement. The chart below uses FFmpeg interleaving order.

| Input | MK2 logical slots, in incoming order | Output |
|---|---|---|
| Mono | FC 2 | Six channels with the source in center |
| Stereo | FL 0, FR 1, optional estimated FC 2 and SL/SR 6/7 | Six channels |
| 5.1 or 5.1(side) | 0, 1, 2, 3, 6, 7 | Six-channel FLAC, original surround pair mapped into the FLAC rear pair |
| 7.1 | 0, 1, 2, 3, 10, 11, 6, 7 | Eight-channel FLAC, or six in Room modes |
| 7.1.2 or 7.1.4 | 7.1 plus 12/13 and optionally 14/15 | Full inputs through the selected analysis. Heights fold into adjacent horizontal pairs at 0.5 with the related horizontal gain at 0.8660254. Room modes use Flex's own height coefficients. |

The front and rear feeds share a linked sample limiter at 0.79 full scale with a gradual release. The LFE starts as the original dedicated channel. The limiter and Night Cinema can attenuate it. Extra LFE is never synthesized. Custom speaker crossover, protection and the downstream amplification remain on the bar. Sample limiting cannot establish an intersample or acoustic ceiling.

The initial master step comes from JBL One's 0–32 level. During active enhanced sessions, [volume.py](../control/player/volume.py) reads the bar's integer-percent master using UPnP about every three seconds and estimates the corresponding step. A local pipe supplies reference updates to the worker, with a maximum change of 0.25 dB per 256 samples in the vocal analysis reference. After three missed readings it requests step 24, a no-boost reference. This has no effect on the bar's master control. Already buffered audio reflects earlier readings. Cast music is rendered with the initial reference only.

## Measurements and what they mean

- On a quiet multichannel test, SmartDetails approached +3 dB on full-range channels at step 6 and unity at 24. The unboosted LFE was sample-identical.
- Original and MK2 Voice cascaded on a strong 715 Hz test yielded +12.81 dB at step 12. The individual gains were about +5.94 and +6.00 dB. Actual behavior depends on the signal. These offline trials motivated the [temporary PureVoice guard](../control/voice_session.py).
- The complete Rear Clarity path raised a quiet rear 2 kHz tone by 4.24 dB and a separate 180 Hz signal by 2.01 dB. The relative change favors 2 kHz by about 2.23 dB. On the same 5.1 and 7.1 inputs, FL, FR, FC and LFE were sample-identical. Bass Focus attenuated 180 Hz by 1.50 dB.
- The same ARM runner, preprocessor and Flex library ran on two isolated sets of system libraries under QEMU, including the original firmware loader. All 55 mode/input-count combinations returned identical PCM. The previous 50 outputs also remained byte-identical when Surround Plus was added. [Budget notes](budget/README.md). The tests leave real-time scheduling and CPU load on the MT8518, live ALSA integration, calibration interaction, installed SHARC firmware and boot safety unproven.
- With a 0.27 peak 715 Hz center and 0.003 peak rear tones at volume reference 6, Surround Plus added 4.242 dB at 2 kHz and 2.013 dB at 180 Hz compared to Cinema Plus. With a 0.004 center, the difference was +1.242 dB and −0.988 dB because the original analysis already requested the quiet boost. Front left, front right, center and LFE were identical between those two modes in each 5.1 and 7.1 trial below limiting.
- [Alternative two-speaker fold notes](dynamic-fold/README.md) showed similar 5.1 and 7.1 coefficients but an extra 6 dB reduction on heights with mode 3. Room playback keeps mode 2 with LFE muted at the renderer input.
- used simulated reference steps 6 → 24 → 6 on a local PCM worker. At step 24 the low-level boost subsided. At 6 it returned. The actual bar stayed at 6. No test changed its master to 24.

## Reproduction and analysis workspaces

The lab is private to this installation. Reuse requires the matching supplied firmware libraries. Do not publish the binaries, private device state or pairing files.

```bash
cd /path/to/jbl-bar-1300x-mk2-processing/dsp-lab
./build.sh mix
cp runtime/mix original-runtime/mix
python3 -B validate.py
python3 -B qualify71.py
python3 -B original_check.py
python3 -B qualify_mix.py
python3 -B surround_plus.py
```

The loader, original and MK2 runtime variants are kept separate.

| Library | SHA-256 |
|---|---|
| MK2 product PrePP | `14ed79fd3eb80234923d158bc44e56ade9fc6bab8bcb95437af4120552aca979` |
| MK2 FlexRenderer | `175db43795b277fd054ff5b4a4565f98528b83cbac289085da1d9597de2f683c` |

Open `MK2_Audio.gpr` in Ghidra with its sibling .rep directory. For IDA, use `prepp.elf.i64` and `flex.elf.i64`. Reopen records are `here for Ghidra` and `here for IDA`. ELF addresses are distinguished from Ghidra's load bias by the import scripts. See also `original voice labels` and [audio-interface annotations](../docs/FIRMWARE-ANALYSIS.md).
