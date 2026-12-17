#!/bin/bash
# Build two fully separate ARM32 programs. Only the native one can be bundled.
set -euo pipefail
cd "$(dirname "$0")"
umask 077
lab="$PWD/../dsp-lab"
tc="${ARMHF_SYSROOT:-/usr/arm-linux-gnueabihf}"
runtime="${VENDOR_RUNTIME_DIR:-$lab/runtime}"
gcc="${ARM_GCC:-arm-linux-gnueabi-gcc}"
ld="${ARM_LD:-arm-linux-gnueabi-ld}"
voc="${JBL_ORIGINAL_VOC_LIB:-$PWD/../vendor/libharman_voc.so}"
test -f "$voc" || { echo "Place the original PureVoice library at $voc or set JBL_ORIGINAL_VOC_LIB" >&2; exit 1; }
mkdir -p build/runtime
for lib in ld-linux-armhf.so.3 libc.so.6 libdl.so.2 libm.so.6 libstdc++.so.6 libpthread.so.0 librt.so.1 libgcc_s.so.1 libflex_rendering.so.2 libharman_dsp_prepp.so; do
    cp "$runtime/$lib" build/runtime/
done
cp "$voc" build/runtime/libharman_voc.so
(
    cd build/runtime
    sha256sum -c <<'SUM'
14ed79fd3eb80234923d158bc44e56ade9fc6bab8bcb95437af4120552aca979  libharman_dsp_prepp.so
175db43795b277fd054ff5b4a4565f98528b83cbac289085da1d9597de2f683c  libflex_rendering.so.2
8d6b9cca7d8d567a447f9c95e4d391442d0e10711ed92a5bd7d8a34f529dfa4d  libharman_voc.so
SUM
)
flags=(-std=gnu11 -nostdinc -isystem "$("$gcc" -print-file-name=include)" -isystem "$tc/include"
    -Wall -Wextra -Werror -Wno-unused-function -mfpu=neon-vfpv4 -mfloat-abi=hard -march=armv7-a
    -marm -O3 -fno-strict-aliasing -fno-pie -fstack-protector-strong)
{
    echo '#include <signal.h>'
    echo '#include <time.h>'
    echo '#include <ucontext.h>'
    sed -n '/^static uintptr_t voc_base;/,/^static int32_t pcm32/{ /^static int32_t pcm32/!p; }' "$lab/original-voice/probe.c"
    cat <<'EOF'
static int setup_lab_clock(void *library, uintptr_t base) {
    int (*test)(void)=dlsym(library,"fftwf_have_simd_neon");
    if(!test||!test())return 0;
    voc_base=base;
    struct sigaction action={.sa_sigaction=emulate_fftw_counter,.sa_flags=SA_SIGINFO};
    sigemptyset(&action.sa_mask);
    return sigaction(SIGILL,&action,NULL)==0;
}
EOF
} >build/clock_for_emulator.h
"$gcc" "${flags[@]}" -c stage/stage.c -o build/stage.o
for exe in meter meter-lab; do
    extra=()
    if [[ "$exe" == meter-lab ]]; then extra=(-DLAB_QEMU); fi
    "$gcc" "${flags[@]}" "${extra[@]}" -c meter.c -o "build/$exe.o"
    dir=$PWD/build/runtime
    "$ld" -o "$dir/$exe" -z relro -z now -z noexecstack --dynamic-linker=/lib/ld-linux-armhf.so.3 \
      -rpath-link "$dir" "$tc/lib/crt1.o" "$tc/lib/crti.o" "build/$exe.o" build/stage.o \
      "$dir/libm.so.6" "$dir/libdl.so.2" "$dir/libc.so.6" "$dir/libgcc_s.so.1" "$dir/ld-linux-armhf.so.3" "$tc/lib/crtn.o"
done
if readelf -Ws build/runtime/meter | grep -Eq 'sigaction|emulate_fftw_counter'; then exit 2; fi
sha256sum build/runtime/{meter,meter-lab} stage/stage.[ch] meter.c spectrum.h
