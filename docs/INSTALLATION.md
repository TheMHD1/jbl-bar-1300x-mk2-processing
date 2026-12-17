# Installation and operation

This guide sets up the reference topology:

- **JBL Bar 1300X** on original firmware `25.52.31.80.00` (unchanged)
- **Ugoos** running CoreELEC/Kodi 22 (ARM64)
- **Linux home server** running the controller
- **Local network** allowing controller↔JBL and controller↔Ugoos traffic
- Optional TV side reinforcement is **not** part of this repository

No firmware, boot files, calibration data or speaker protection parameters are
written to the JBL. The controller changes only ordinary user sound settings
(EQ, rear level, **JBL Smart Mode**, **PureVoice**, **Personal Listening**,
source/volume readback as needed) and exposes project modes built on the MK2
**PureVoice 2.0**, **SmartDetails** and Flex stages.

## 1. Get the firmware libraries

Use the companion firmware repository to download, decrypt and unpack your own
authorized firmware packages:

- <https://github.com/TheMHD1/jbl-bar-1300x-firmware-acquisition>

You need:

| File | SHA-256 | Where to place |
|---|---|---|
| MK2 `libharman_dsp_prepp.so` | `14ed79fd3eb80234923d158bc44e56ade9fc6bab8bcb95437af4120552aca979` | `dsp-lab/runtime/` |
| MK2 `libflex_rendering.so.2` | `175db43795b277fd054ff5b4a4565f98528b83cbac289085da1d9597de2f683c` | `dsp-lab/runtime/` |
| Original `libharman_voc.so` | `8d6b9cca7d8d567a447f9c95e4d391442d0e10711ed92a5bd7d8a34f529dfa4d` | `vendor/libharman_voc.so` |
| ARM32 runtime loader/libs | from your own firmware/Ugoos | `dsp-lab/runtime/` |

`libharman_dsp_prepp.so` and `libflex_rendering.so.2` are in the unpacked MK2
`26.33.11.83.00` `system-root`; `libharman_voc.so` is in the original
`25.52.31.80.00` `system-root`. The runtime files are
`ld-linux-armhf.so.3`, `libc.so.6`, `libdl.so.2`, `libm.so.6`,
`libstdc++.so.6`, `libpthread.so.0`, `librt.so.1` and `libgcc_s.so.1`.
No vendor files are committed to this repository.

The companion root-access repository documents local access to the original
Bar 1300X if you need it for firmware/key extraction or diagnostics:

- <https://github.com/TheMHD1/jbl-bar-1300x-root-access>

## 2. Prepare the controller host

Install Python 3.11+ and system tools (`debugfs` is only needed when unpacking
firmware; build tools are covered below):

```bash
python3 -m venv control/.venv
control/.venv/bin/pip install -r control/requirements.txt
```

The controller talks to the speaker through the public Home Assistant JBL
integration component (`custom_components/jbl_integration` from
<https://github.com/MrBearPresident/JBL_Soundbar>):

```bash
git clone https://github.com/MrBearPresident/JBL_Soundbar.git \
  "$HOME/.local/share/jbl-bar1300/JBL_Soundbar"
export JBL_COMPONENT_ROOT="$HOME/.local/share/jbl-bar1300/JBL_Soundbar"
```

(You can place it anywhere; set `JBL_COMPONENT_ROOT` in the environment file.)

### Environment file

Copy `config.example.env` to `~/.config/jbl-1300x.env` (mode 600) and fill in:

| Variable | Meaning |
|---|---|
| `JBL_HOST` | IPv4/hostname of the original JBL Bar 1300X |
| `UGOOS_HOST` | IPv4/hostname of the Ugoos player box |
| `UGOOS_USER` / `UGOOS_PORT` | SSH user/port on the Ugoos (default `root`/`22`) |
| `UGOOS_REMOTE` | Writable media/runtime directory on the Ugoos (e.g. `/storage/videos/jbl-runtime`) |
| `JBL_CONTROLLER_HOST` | Server LAN address the web console binds to (also used in origin checks) |
| `JBL_CONTROLLER_PORT` | Controller HTTP port (default `18743`) |
| `JBL_PLAYER_ROOT` | Installed player bundle directory on the Ugoos |
| `JBL_COMPONENT_ROOT` | Local clone path of `JBL_Soundbar` |
| `JBL_NFS_HOST` | Optional NFS media server address; empty disables NFS paths |
| `JBL_MEDIA_ROOTS` | Colon-separated local media roots on the Ugoos (default `/storage/videos`) |
| `JBL_KODI_TEMP` | Writable temporary folder on the Ugoos for Cast/diagnostics |
| `JBL_CAST_HOST` | Address the Ugoos uses in its temporary Cast stream URL (normally the Ugoos LAN IP) |

Set up passwordless SSH from the controller host to `UGOOS_USER@UGOOS_HOST`
with host-key checking enabled (`ugoos.py` uses `StrictHostKeyChecking=yes` and
`BatchMode=yes`). Add/verify the Ugoos host key in `~/.ssh/known_hosts` and use
a dedicated key.

Enable Kodi's local JSON-RPC web server on the Ugoos so the local helper can
connect to `127.0.0.1:9090` over SSH.

Keep the controller on a trusted LAN and configure the host firewall to permit
only the Ugoos to reach TCP `JBL_CONTROLLER_PORT`:

```bash
# Example nftables/iptables intent: allow Ugoos -> controller:18743 only.
# Use your distribution's firewall tooling (UFW, firewalld, nftables).
```

Do not port-forward or expose the controller to the Internet. The private
controller HTTP route is not TLS encrypted.

## 3. Build the native components

Ensure you have an ARMv7 hard-float cross compiler/sysroot and an AArch64 cross
compiler. The scripts accept environment overrides:

```bash
export ARM_GCC=${ARM_GCC:-arm-linux-gnueabi-gcc}
export ARM_LD=${ARM_LD:-arm-linux-gnueabi-ld}
export ARMHF_SYSROOT=${ARMHF_SYSROOT:-/usr/arm-linux-gnueabihf}
export CROSS_PREFIX=${CROSS_PREFIX:-aarch64-linux-gnu-}
```

Place the vendor libraries/runtime files from step 1 in `dsp-lab/runtime/`.

### DSP worker (`dsp-lab/runtime/mix`)

```bash
cd dsp-lab
./build.sh mix
cd ..
```

This builds the ARM32 worker from `dsp-lab/mix.c` against the hard-float
headers/libs and the extracted runtime/vendor libraries. See
`dsp-lab/vendor/README.md` for required files and hashes.

### Custom native FFmpeg (`control/native-player/build/remix-arm64`)

```bash
cd control/native-player
./build.sh arm64
cd ../..
```

The script downloads the pinned upstream FFmpeg revision, applies
`picture-fix.patch`, adds the `barpcm` filter (`af_barpcm.c`), and cross-builds
a restricted local-protocol FFmpeg. If your cross sysroot provides zlib, pass
its include/lib flags through `EXTRA_CFLAGS` / `EXTRA_LDFLAGS`; otherwise
disable/omit zlib for your setup as needed. The result is
`control/native-player/build/remix-arm64`.

### Indexed-seek helper (`control/seek-lab/build/cuepoints-aarch64`)

```bash
cd control/seek-lab
./build-cuepoints.sh
cd ../..
```

Builds `cuepoints-host` and `cuepoints-aarch64` from `cuepoints.c`.

### Immersive Match meter (`post-render/build/runtime/meter`)

Place your original `libharman_voc.so` at `vendor/libharman_voc.so` (or set
`JBL_ORIGINAL_VOC_LIB`):

```bash
cd post-render
./build-meter.sh
cd ..
```

This builds `meter`/`meter-lab` and copies the runtime libraries into
`post-render/build/runtime/`. It relies on `dsp-lab/runtime/` containing the
vendor/runtime files and `dsp-lab/original-voice/probe.c` for the FFTW timer
emulation header.

## 4. Pair and deploy to the Ugoos

From `control/` with `~/.config/jbl-1300x.env` loaded:

```bash
cd control
set -a
. "$HOME/.config/jbl-1300x.env"
set +a

# 1. Generate the local controller pairing key, connection.json and pairing card
.venv/bin/python -B pair.py

# 2. Build/stage/promote the player bundle on the Ugoos while Kodi is idle
.venv/bin/python -B deploy_player.py

# 3. Install the Kodi program add-on and private connection.json
.venv/bin/python -B install_kodi.py
```

`deploy_player.py` packages the built DSP/FFmpeg/cuepoints/meter/player files,
checks pinned vendor-library hashes, stages them in `JBL_PLAYER_ROOT`, runs
smoke checks on the Ugoos, and promotes only while Kodi is idle. `install_kodi.py`
installs `control/kodi/script.jbl1300x.companion/` into Kodi, copies the
private `state/connection.json`, and runs a self-test. Add the Kodi Favourite
with:

```bash
.venv/bin/python -B shortcut.py add
```

### Controller service

Install the user service template:

```bash
cp control/jbl-listen.service "$HOME/.config/systemd/user/jbl-listen.service"
# Edit WorkingDirectory/ExecStart if the repository is not at ~/jbl-bar-1300x-mk2-processing
systemctl --user daemon-reload
systemctl --user enable --now jbl-listen.service
```

The unit loads `~/.config/jbl-1300x.env`. `state/`, logs and pairing files are
local and ignored by git; keep them private.

## 5. Use

- Open `http://$JBL_CONTROLLER_HOST:$JBL_CONTROLLER_PORT/` in a browser on the
  controller host or an allowed local client. Enter the pairing key shown in
  `control/state/connection.json` / `control/state/pairing-card.html`.
- On Kodi use **Add-ons → Program add-ons → JBL Bar 1300X** or the installed
  **Favourites** entry. The web and Kodi UIs expose EQ, rear level, PureVoice,
  Smart Mode, Personal Listening, listening modes, Auto, Long pause, Immersive
  Match, Original audio and undo/restore.

Typical operation:

1. Start a movie/show in Kodi normally. With **Auto** on, eligible decoded video
   is reopened once with the selected enhanced mode; compatible Dolby/DTS
   passthrough can run **Immersive Match** while keeping the original bitstream.
2. Choose **Original audio** in the add-on/console to return to the normal
   selected soundtrack, including Atmos/DTS:X passthrough.
3. **Undo** reverses the most recent verified bar change; **Restore original**
   returns the saved baseline. Do not run heavy calibration or change speaker
   wiring while testing.

## 6. Restore / remove

Manual rollback (the deployed bundle contains no destructive service):

1. Stop playback and select **Original audio**; use **Restore original** in the
   controller if available. Confirm baseline EQ, rear level, PureVoice and
   Smart Mode in JBL One or the controller.
2. Stop/disable the controller service:
   `systemctl --user disable --now jbl-listen.service`.
3. Remove the Kodi favourite (`python3 -B shortcut.py remove`), disable/remove
   the add-on, and remove the installed player bundle from `JBL_PLAYER_ROOT`.
4. Remove the temporary firewall rule permitting Ugoos → controller port.
5. Delete local `control/state/` and `~/.config/jbl-1300x.env` if desired.

No step above touches JBL firmware, bootloader, calibration, amplifier tuning,
wireless pairing or TV firmware. Keep JBL One available to verify settings.

## 7. Troubleshooting

- **`JBL_COMPONENT_ROOT`/Home Assistant import errors:** ensure `requirements.txt`
  is installed in the venv and the integration repo path contains
  `custom_components/jbl_integration`.
- **SSH failures:** verify key login, `UGOOS_HOST`, `UGOOS_USER`, `UGOOS_PORT`,
  and that `~/.ssh/known_hosts` contains the Ugoos host key.
- **Kodi add-on cannot connect:** confirm `JBL_CONTROLLER_HOST` is the LAN IP
  used in `state/connection.json`, the service is running, and the server
  firewall allows TCP `JBL_CONTROLLER_PORT` from the Ugoos.
- **Enhanced playback returns to original:** check the media format is
  supported, the title is not DRM/protected, Kodi's web server/pairing is
  working, and the player bundle build/player logs on the Ugoos succeeded.
- **No rears / modes rejected:** undock and connect both rears; check rear
  battery/status and HDMI 1 selection; some modes require both rears online.
- **No audio / wrong timing:** verify HDMI 1, low master level, JBL audio sync
  0, and that the Ugoos ALSA output is the expected 48 kHz PCM device. Use
  **Original audio** to return immediately to bitstream playback.

See [`DSP-PIPELINE.md`](DSP-PIPELINE.md), [`FIRMWARE-ANALYSIS.md`](FIRMWARE-ANALYSIS.md)
and [`HANDOFF.md`](HANDOFF.md) for deeper technical details and limits.
