#!/bin/bash
# Build the ARM32 DSP worker (`mix` by default) against ARMv7 hard-float
# headers/libraries and the vendor runtime files extracted from your own
# MK2 firmware (see vendor/README.md).
set -eu
cd "$(dirname "$0")"
src=${1:-mix}
gcc=${ARM_GCC:-arm-linux-gnueabi-gcc}
ld=${ARM_LD:-arm-linux-gnueabi-ld}
sysroot=${ARMHF_SYSROOT:-/usr/arm-linux-gnueabihf}
mkdir -p runtime
"$gcc" -std=gnu11 -nostdinc -isystem "$("$gcc" -print-file-name=include)" -isystem "$sysroot/include" -Wall -Wextra -mfpu=neon-vfpv4 -mfloat-abi=hard -march=armv7-a -marm -O2 -fno-pie -fno-stack-protector -c "$src.c" -o "$src.o"
"$ld" -o "runtime/$src" --dynamic-linker=/lib/ld-linux-armhf.so.3 -rpath-link "$PWD/runtime" "$sysroot/lib/crt1.o" "$sysroot/lib/crti.o" "$src.o" runtime/libharman_dsp_prepp.so runtime/libflex_rendering.so.2 runtime/libgcc_s.so.1 runtime/libm.so.6 runtime/libc.so.6 "$sysroot/lib/crtn.o"
