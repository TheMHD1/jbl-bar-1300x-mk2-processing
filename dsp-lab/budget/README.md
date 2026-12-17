# Original-runtime DSP instruction budget

> Historical lab notes: some analysis scripts, databases, logs and result files referenced below are intentionally omitted from this public repository.


The table records the initial Surround Plus build. The [updated pair detector](../pairs/README.md) `measured` 138.0 and 204.3 million guest instructions per audio second for six and eight output channels, respectively. Eight-channel program break growth peaked at 2,616 KiB. The `hardware tests` measure complete player throughput.

This counts guest ARM instructions for the lab `mix` executable under QEMU Cortex-A7 with the original 1300X runtime libraries. The fixture sends interleaved 48 kHz float PCM in 256-frame blocks through the normal runner entry point. The 6- and 8-channel inputs use independent amplitude-modulated tones at a peak amplitude of 0.012 and volume step 12. The 8-channel room modes produce six output channels. Other profiles preserve the input channel count in this matrix.

| Profile | 6-channel input, millions of guest instructions per audio second | 8-channel input, millions of guest instructions per audio second | Peak `brk` growth, KiB |
| --- | ---: | ---: | ---: |
| Bass focus | 24.4 | 34.2 | 132 |
| Room mono | 29.6 | 31.7 | 132 |
| Room stereo | 29.6 | 31.7 | 132 |
| Wide | 43.1 | 59.2 | 132 |
| Details | 47.0 | 55.0 | 680 |
| Rear clarity | 49.1 | 60.7 | 680 |
| Voice | 66.3 | 74.3 | 680 |
| Clear | 88.6 | 96.6 | 680 |
| Night cinema | 95.8 | 105.4 | 680 |
| Cinema Plus | 111.3 | 127.4 | 812 |
| Surround Plus | 138.9 | 159.2 | 1,380 |

Both channel layouts recorded the same `brk` growth within each profile. All runs requested 24 KiB across non-fixed anonymous read-write mappings. The `mix` ELF also has a 70,688-byte `.bss` section. `Current runner results including Surround Plus` contain the full traces' counts, allocator observations and binary hashes.

During `the earlier ten-mode run`, measured longer-run rates for Cinema Plus and Night Cinema were within 0.07% of that build's short trials. The compact and single-instruction traces exactly matched both instruction counts and output hashes in the repeated Cinema Plus 8-channel check. The first single-instruction repeat varied by 364 instructions across the five-block run, with the same output hash.

## Method

- The installed QEMU ARM 10.2.1 lacks `-plugin`. The reference count uses `-one-insn-per-tb -d exec,nochain,strace` so each logged translation-block entry represents one guest instruction in the emulator. The faster count uses `-d exec,nochain,in_asm,strace`, pairs each translated block's bytes with the corresponding execution record, and counts ARM or Thumb instructions using that QEMU build's mode flags. The compact path requires the verified emulator build. The script stops on mismatched translation records and checks the completed audio frame count, output sample count, and finite output.
- The measurement subtracts the complete short run from the complete long run to reduce the contribution of process startup and teardown. It divides the instruction difference by the audio duration difference. The matrix uses one and nine blocks, and the longer check uses nine and 33 blocks. Each run starts a new process. Content, volume, input layout, decoder implementation, libc, and the runner's data-dependent branches can change the count. The fixture uses a regular file on stdin and a temporary file on stdout. The count includes the runner's guest-side I/O and libraries, while a production pipe and mixer can incur different overhead.
- QEMU's guest syscall trace supplies the high-water increase above the initial `brk(NULL)` and the sum of requested non-fixed anonymous read-write `mmap2` bytes. These are allocator and mapping observations. They exclude file-backed segments, ELF `.bss`, stack, other mappings, and the surrounding system. The `brk` value includes allocator capacity and bookkeeping. The `mmap2` sum covers qualifying requests over the run, including startup, without assuming every mapped page was touched or every mapping remained live.

To reproduce in the lab workspace, run `python3 measure.py --long 9` from this directory. Use `--trace single --profile cinema-plus --channels 8 --long 5` for the slower reference count and `--short 9 --long 33 --profile cinema-plus --profile night-cinema` for the longer check. The script records the QEMU and guest runtime SHA-256 hashes. It runs the supplied original-runtime binary read-only in a network-isolated Bubblewrap namespace and streams the instruction trace without retaining a raw log. `Measurement script`

Use the instruction rate to compare the measured guest workloads. Native CPU utilization, instruction throughput, real-time scheduling margin, and total device memory use remain unmeasured. NEON instructions count as one instruction regardless of the work they do. Host QEMU time and memory do not enter the results.
