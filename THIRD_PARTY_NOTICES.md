# Third-party notices and credits

## MrBearPresident/JBL_Soundbar

The controller uses the public JBL local Home Assistant integration component
(`custom_components/jbl_integration`) from:

- **MrBearPresident/JBL_Soundbar** — <https://github.com/MrBearPresident/JBL_Soundbar>
- MIT License, Copyright (c) 2025 Jerre Latruwe

The component is not redistributed here; install it from its own repository and
follow its license and notices. It provides the local mTLS client identity and
Home Assistant coordinator used by `control/jbl_component.py`.

## FFmpeg

`control/native-player/build.sh` downloads upstream FFmpeg at a pinned revision
from <https://github.com/FFmpeg/FFmpeg> and applies the local `barpcm` filter
and picture-streaming patch. FFmpeg is not bundled in this repository; its
license and copyright notices apply to the built binary.

## JBL/Harman firmware

No JBL/Harman firmware images, vendor libraries, device keys or extracted
filesystem contents are included. Users must obtain them from their own
authorized devices; firmware and reverse engineering remain subject to the
original authors' rights.

## Python dependencies

`control/requirements.txt` lists open-source Python dependencies
(`aiohttp`, `homeassistant`, `pychromecast`, `cryptography`). Refer to each
project's license when installing.
