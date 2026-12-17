# Seekable Kodi playback lab

Stock Kodi can seek a loopback Matroska stream when the URL represents a stable file with a known length. Kodi’s HTTP input disables seeking for a zero or unknown length, chunked responses, or `Accept-Ranges: none`. A seek reopens the URL at a byte offset. Kodi’s FFmpeg demuxer then uses `av_seek_frame()` and the Matroska cue table to translate a requested time into an offset. [CoreELEC HTTP input](https://github.com/xbmc/xbmc/blob/master/xbmc/filesystem/CurlFile.cpp:1222) · [CoreELEC demux seeking](https://github.com/xbmc/xbmc/blob/master/xbmc/cores/VideoPlayer/DVDDemuxers/DVDDemuxFFmpeg.cpp:1414)

## Offline results

`proof.py` serves a generated 18-second Main 10 HEVC title from a virtual file with front-loaded Cues and two cached slots. A seek to 14.1 seconds opened real HTTP ranges around the target and skipped the intervening slots. Eight consecutive copied HEVC packets matched the original SHA-256 hashes and PTS values. The output retained BT.2020/PQ signaling, 24-bit FLAC, and the selected SubRip subtitle. The fixture uses local FFmpeg and ffprobe.

The proof’s independent FFmpeg invocations produce overlapping packets at GOP boundaries during sequential playback. A full read returned 232 video packets where the source had 216. Keep a continuous muxer for sequential playback and partition its packets at known decode-order boundaries. Confirm timestamp order, lossless video packet identity, and sample-continuous audio before using this transport for a real session.

`cue_index.py` reads one video track’s source MKV index without decoding media. It uses a bounded SeekHead walk with a bounded top-level fallback. `read_index(path, video_ordinal=0)` returns the physical file size, Segment payload bounds, TimestampScale, declared duration, track number, codec ID, and cue points. Cue times are integer milliseconds on the source Segment timeline, with exact timestamps retained as integer nanoseconds. A cue has an absolute Cluster offset and may include an offset relative to the Cluster payload. `checked_cluster_payload()` verifies the Cluster header before using an individual cue and returns the absolute payload position. Track selection uses the order of the video entries in Matroska Tracks.

The parser tests cover a generated HEVC title, a nondefault time scale, individual video-track selection, an omitted SeekHead or relative offset, malformed bounds, and a nonregular input. A temporary copy of the local Surround test clip had 90 valid AVC cues, a declared duration of 90,016 ms, and its first cue at 5 ms.

Run the tests from this directory.

```sh
python3 -B -m unittest -v test_cue_index.py
python3 -B proof.py
```

## Static Cues reader

`cuepoints.c` parses the Cues element’s payload from stdin. Pass one decimal Matroska `TrackNumber` as the argument. When started as root, the helper clears supplementary groups and drops to UID and GID 65534 before reading stdin. The parser reads a maximum of 24 MiB and checks up to 1,000,000 entries across tracks and buffers at most 262,144 selected video records. It writes no records if structural validation fails.

Each stdout record is four little-endian unsigned 64-bit integers in input order. They contain the raw CueTime, Segment-relative CueClusterPosition, CueRelativePosition or `UINT64_MAX`, and the CuePoint’s offset within the supplied payload. Status 0 means success, status 2 means invalid input or no matching points, and status 3 indicates an I/O or privilege error.

The caller keeps Segment and Cluster validation, timeline conversion, and cross-cue ordering checks. The helper can replace the Python reader’s nested Cues traversal after the file and Cues table bounds have been checked.

```python
payload = _bytes(source, cues, _TABLE_LIMITS[_CUES])
result = subprocess.run(
    [str(helper), str(track)],
    input=payload, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
    check=True, timeout=3,
)
for ticks, cluster_relative, relative, entry_offset in struct.iter_unpack("<QQQQ", result.stdout):
    timestamp_ns = ticks * scale
    cluster_offset = segment.body + cluster_relative
    relative_offset = None if relative == (1 << 64) - 1 else relative
    cue_offset = cues.body + entry_offset
    # Use the existing timeline and offset checks before adding this CuePoint.
```

Build and run Python reference parity tests for both static executables. The ARM tests use `qemu-aarch64` from `PATH`. The root-path trace under QEMU confirmed that UID, GID, and supplementary groups changed before the first stdin read.

```sh
./build-cuepoints.sh
python3 -B -m unittest -v test_cuepoints.py
```

A repeated build produced byte-identical host and ARM executables with the same toolchains. On the workstation, a synthetic 306 KB Cues table with 10,225 selected entries took a median of 170.2 ms with the Python reference, 3.2 ms with the static host helper, and 32.2 ms with the static ARM helper under QEMU, including process launch and I/O.

## Session design

- Read only the selected local MKV’s metadata to obtain duration, video keyframe times, and Cluster offsets. Use the current enhanced stream for titles with missing or unusable Cues and keep its manual Skip behavior.
- Write a fixed Matroska header with the complete timeline, stable track descriptions, and Cues pointing to preassigned byte offsets. Compute conservative slot sizes from the source byte intervals and the maximum expected lossless audio size, with allowance for subtitle packets and container overhead. Use legal EBML Void padding to fill each slot. Serve a consistent `Content-Length` and proper `206 Content-Range` for byte requests. Memory and temporary storage scale with a small number of active slots.
- Keep one demux, native mix, and mux pipeline open for sequential playback. For a distant read, restart at an indexed random-access point and warm the audio and subtitle decoders before the requested range. Each slot must regenerate identical bytes after cache eviction. Stateful mix settings, changing volume, or a changed source file require a new session URL if they change the bytes represented by an existing slot.
- Preserve video packet order, codec private data, color and mastering fields, and Dolby Vision configuration where applicable. Check open GOP and B-frame boundaries. Retain selected subtitles and required fonts. Verify captions that cross a seek boundary, particularly PGS display sets and ASS events with prior state.
- Report elapsed time on the same original timeline, and resume the original selected audio and subtitle after leaving. The temporary URL can remain private and disposable. Kodi library history can be left alone.

## Other routes

| Route | Feasibility and cost |
| --- | --- |
| HTTP Matroska with Cues and fixed byte offsets | Uses Kodi’s existing file path and supports HEVC, FLAC, and Matroska subtitle codecs in one container. Requires deterministic slot contents, careful packet partitioning, and range handling that tolerates Kodi’s concurrent probe and playback requests. |
| FFmpeg concat manifest | Desktop FFmpeg opened an HTTP manifest and its relative Matroska URLs. Accurate segment timestamps and inner byte ranges are still necessary. The local Kodi source has no default `.ffconcat` video extension, and no stock Kodi handoff has been demonstrated. |
| HLS or DASH | Stock Kodi directs HLS to FFmpeg. HLS transport-stream muxing has no interoperable FLAC track for this use. fMP4 carries HEVC and can carry FLAC, but preserving the full set of MKV subtitle formats would require format-specific packaging and playback verification. |
| PVR or timeshift | A circular buffer only gives access to material that has arrived. Full-file seek would also need a random-access source and a PVR connection or input-stream component. |
| External audio sidecar | Kodi scans nearby audio files for supported local video paths and skips this scan for internet streams. A normal complete sidecar could be played, while a lazily generated seekable sidecar would still require a virtual-file mechanism. |

[HLS input selection](https://github.com/xbmc/xbmc/blob/master/xbmc/cores/VideoPlayer/DVDInputStreams/DVDFactoryInputStream.cpp:169) · [Default Kodi video extensions](https://github.com/xbmc/xbmc/blob/master/xbmc/settings/AdvancedSettings.cpp:529) · [External audio scan](https://github.com/xbmc/xbmc/blob/master/xbmc/Util.cpp:2393)
