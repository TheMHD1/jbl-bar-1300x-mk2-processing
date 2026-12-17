#!/bin/sh
set -eu

cd -- "$(dirname -- "$0")"
export LC_ALL=C
export SOURCE_DATE_EPOCH=0
build_dir=${1:-build}
mkdir -p -- "$build_dir"

build() {
    compiler=$1
    name=$2
    "$compiler" -std=c11 -O2 -Wall -Wextra -Wconversion -Werror -Wpedantic \
        -static -s -Wl,--build-id=none -ffile-prefix-map="$PWD"=. \
        cuepoints.c -o "$build_dir/$name"
}

build "${CC:-cc}" cuepoints-host
build "${AARCH64_CC:-aarch64-linux-gnu-gcc}" cuepoints-aarch64
