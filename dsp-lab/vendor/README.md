# Vendor firmware libraries (not included)

The DSP worker links against ARM32 libraries extracted from your own authorized
JBL firmware. No vendor binaries are redistributed in this repository.

Place these files in `dsp-lab/runtime/` (or point `VENDOR_RUNTIME_DIR` at a
directory containing them):

| File | SHA-256 | Source |
|---|---|---|
| `libharman_dsp_prepp.so` | `14ed79fd3eb80234923d158bc44e56ade9fc6bab8bcb95437af4120552aca979` | MK2 `26.33.11.83.00` root filesystem |
| `libflex_rendering.so.2` | `175db43795b277fd054ff5b4a4565f98528b83cbac289085da1d9597de2f683c` | MK2 `26.33.11.83.00` root filesystem |
| `libharman_voc.so` | `8d6b9cca7d8d567a447f9c95e4d391442d0e10711ed92a5bd7d8a34f529dfa4d` | Original Bar 1300 `25.52.31.80.00` root filesystem (`usr/lib/`) |

Also provide the ARM32 runtime loader/libraries that match your target runtime
(`ld-linux-armhf.so.3`, `libc.so.6`, `libdl.so.2`, `libm.so.6`,
`libstdc++.so.6`, `libpthread.so.0`, `librt.so.1`, `libgcc_s.so.1`), copied
from your own firmware/Ugoos runtime and placed in `dsp-lab/runtime/`.

Extract firmware images with the companion repository
<https://github.com/TheMHD1/jbl-bar-1300x-firmware-acquisition> and use the
paths in its unpacked `system-root/`. Root/device access notes are in
<https://github.com/TheMHD1/jbl-bar-1300x-root-access>.
