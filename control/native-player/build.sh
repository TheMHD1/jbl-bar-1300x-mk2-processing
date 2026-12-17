#!/bin/bash
# Build a private FFmpeg with only local protocols and one inherited PCM socket.
# No system FFmpeg or Kodi library is replaced.
set -euo pipefail
cd "$(dirname "$0")"
root=$PWD
mkdir -p build
cd build
exec 9>build.lock
flock 9
# Same upstream revision as the known-good Ugoos FFmpeg build. Includes the
# DTS:X standard-presentation height decoder. No third-party system paths.
revision=af226e2171027c5a85ea64a3f5e5f315307a54eb
name=FFmpeg-$revision
if ! test -f ffmpeg-dec.tar.gz; then
    curl -fsSL --max-time 120 "https://codeload.github.com/FFmpeg/FFmpeg/tar.gz/$revision" -o ffmpeg-dec.tar.gz
fi
echo "fc5b8d8eb492957e90d2fd7043237601c2e31f0d5f0e10157406402a1cf130b5  ffmpeg-dec.tar.gz" | sha256sum -c -
if ! test -d "$name"; then tar -xzf ffmpeg-dec.tar.gz; fi
if ! grep -q ff_af_barpcm "$name/libavfilter/allfilters.c"; then
    sed -i '/extern const FFFilter ff_af_aformat;/a extern const FFFilter ff_af_barpcm;' "$name/libavfilter/allfilters.c"
    echo 'OBJS-$(CONFIG_BARPCM_FILTER) += af_barpcm.o' >> "$name/libavfilter/Makefile"
fi
if ! cmp -s ../af_barpcm.c "$name/libavfilter/af_barpcm.c"; then cp ../af_barpcm.c "$name/libavfilter/"; fi
if ! grep -q 'Streaming cannot backpatch Tracks' "$name/libavformat/matroskaenc.c"; then
    patch --fuzz=0 -d "$name" -p1 < "$root/picture-fix.patch"
fi
flock -u 9
dir=${1:-arm64}
extra_cflags=${EXTRA_CFLAGS:-}
extra_ldflags=${EXTRA_LDFLAGS:-}
case "$dir" in
    arm64)
        target=(--enable-cross-compile --arch=aarch64 --target-os=linux --cross-prefix="${CROSS_PREFIX:-aarch64-linux-gnu-}" --cpu=cortex-a53) ;;
    host) target=(--disable-x86asm) ;;
    *) echo 'Choose host or arm64'; exit 2 ;;
esac
mkdir -p "dec-$dir"
cd "dec-$dir"
if [[ ! -f config.h || "$root/build.sh" -nt config.h ]]; then
    ../"$name"/configure "${target[@]}" --disable-autodetect --disable-network --disable-doc --disable-debug --disable-programs --enable-ffmpeg --extra-version=jbl1300x-af226e2171 --disable-everything --disable-devices --enable-pthreads \
     --enable-protocol=file,pipe --enable-demuxer=matroska,mov,avi,mpegts,flac,wav,mp3,ogg,aac --enable-muxer=matroska,framecrc,null,pcm_f32le,flac \
     --enable-decoder=dca,truehd,mlp,ac3,eac3,aac,aac_latm,alac,flac,vorbis,opus,mp2,mp2float,mp3,mp3float,pcm_s16le,pcm_s24le,pcm_s32le,pcm_f32le,pcm_f64le,pcm_s16be,pcm_s24be,pcm_bluray,pcm_dvd,hevc,h264,vp9,av1,mpeg2video,mpeg4,webvtt,subrip,ass,pgssub,dvdsub \
     --enable-encoder=ac3,flac,pcm_f32le,pcm_s16le,pcm_s24le,wrapped_avframe --enable-parser=aac,aac_latm,ac3,dca,flac,mlp,mpegaudio,opus,vorbis,h264,hevc,mpegvideo,mpeg4video,vp9,av1,dvdsub \
     --enable-filter=barpcm,aformat,pan,aresample,asetpts,atrim,adelay,highpass,lowpass,equalizer,volume,alimiter,anullsrc,afade,apad,abuffer,abuffersink,anull,anullsink,format,null,trim,fps,buffersink,buffer,scale \
     --enable-bsf=hevc_mp4toannexb,h264_mp4toannexb,extract_extradata,aac_adtstoasc,vp9_superframe,av1_frame_merge,dca_core,truehd_core,filter_units \
     --enable-zlib --extra-cflags="-O2 -fstack-protector-strong $extra_cflags" --extra-ldflags="-Wl,-z,relro,-z,now $extra_ldflags"
fi
grep -q '^#define CONFIG_ZLIB 1$' config.h
make -j"${JOBS:-6}" ffmpeg
install -m 0755 ffmpeg "$root/build/remix-$dir"
