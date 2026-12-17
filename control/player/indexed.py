"""A seekable Matroska view of one continuous enhanced playback pipeline.

The source movie is read only. A front-loaded cue table reserves one byte span for
each indexed group of pictures. We stream the actual remuxed clusters, then an
EBML Void element to reach the next reserved position. Sequential playback keeps
one decoder, mixer, limiter and muxer alive. Only a non-cached seek starts a new
pipeline at an indexed keyframe.
"""

from bisect import bisect_right
from dataclasses import replace
from collections import deque
import contextlib
import http.server
import os
from pathlib import Path
import re
import select
import socket
import struct
import subprocess
import threading
import time
import cue_index

EBML, SEGMENT, INFO, TRACKS, CLUSTER, CUES = (
    0x1A45DFA3,
    0x18538067,
    0x1549A966,
    0x1654AE6B,
    0x1F43B675,
    0x1C53BB6B,
)
ATTACHMENTS = 0x1941A469
CHAPTERS = 0x1043A770
DURATION, SCALE, TIMECODE, CRC, VOID = 0x4489, 0x2AD7B1, 0xE7, 0xBF, 0xEC
BOUND = 32 * 1024 * 1024
WINDOW = 28 * 1024 * 1024
ZERO = bytes(65536)


class InvalidMovie(ValueError):
    pass


class MissingKeyframe(InvalidMovie):
    """Audio stream identity was checked, but no usable video timestamp was returned."""


def vint(value, width=None):
    if width is None:
        width = max(1, ((value + 1).bit_length() + 6) // 7)
    if not 1 <= width <= 8 or not 0 <= value < (1 << (width * 7)) - 1:
        raise InvalidMovie("Invalid EBML integer")
    return ((1 << (7 * width)) | value).to_bytes(width, "big")


def identifier(tag):
    return tag.to_bytes((tag.bit_length() + 7) // 8, "big")


def element(tag, data):
    return identifier(tag) + vint(len(data)) + data


def number(tag, value, width=None):
    if width is None:
        width = max(1, (value.bit_length() + 7) // 8)
    return element(tag, value.to_bytes(width, "big"))


def readint(buf, pos, tag=False):
    if pos >= len(buf) or not buf[pos]:
        raise InvalidMovie("Missing EBML integer")
    width = 9 - buf[pos].bit_length()
    if width > (4 if tag else 8) or pos + width > len(buf):
        raise InvalidMovie("Invalid width")
    value = int.from_bytes(buf[pos : pos + width], "big")
    return (value if tag else value ^ (1 << (7 * width))), pos + width


def children(buf):
    pos = 0
    while pos < len(buf):
        tag, sz = readint(buf, pos, True)
        size, start = readint(buf, sz)
        end = start + size
        if end > len(buf):
            raise InvalidMovie("Truncated EBML child")
        yield tag, pos, start, end
        pos = end


class Reader:
    """A bounded reader for our own FFmpeg's stdout only."""

    def __init__(self, source, prefix):
        self.source = source
        self.buffer = bytearray(prefix)
        self.start = 0

    def exact(self, count, allow_eof=False):
        if not 0 <= count <= BOUND:
            raise InvalidMovie("Unexpected cluster size")
        deadline = time.monotonic() + 12
        while len(self.buffer) - self.start < count:
            if self.start:
                del self.buffer[: self.start]
                self.start = 0
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([self.source], [], [], remaining)[0]:
                raise InvalidMovie("Remux stalled")
            data = os.read(self.source.fileno(), 65536)
            if not data:
                if allow_eof and not self.buffer:
                    return b""
                raise InvalidMovie("Truncated remux")
            self.buffer.extend(data)
        start = self.start
        self.start += count
        return bytes(memoryview(self.buffer)[start : self.start])

    def integer(self, tag=False, allow_eof=False):
        byte = self.exact(1, allow_eof)
        if not byte:
            return None
        width = 9 - byte[0].bit_length()
        if width > (4 if tag else 8):
            raise InvalidMovie("Bad Matroska integer")
        return readint(byte + self.exact(width - 1), 0, tag)[0]

    def elements(self):
        while True:
            tag = self.integer(True, True)
            if tag is None:
                return
            size = self.integer()
            if tag == SEGMENT:
                continue
            yield tag, self.exact(size)


def split_header(reader):
    headers = {}
    total = 0
    for tag, data in reader.elements():
        if tag == CLUSTER:
            if not all(t in headers for t in [EBML, INFO, TRACKS]):
                raise InvalidMovie("Missing remux header")
            return headers, data
        total += len(data)
        if total > 12 * 1024 * 1024:
            raise InvalidMovie("Oversized header")
        if tag in (EBML, INFO, TRACKS, ATTACHMENTS, CHAPTERS):
            headers[tag] = data
    raise InvalidMovie("No video data")


def key_time(buf, base):
    # barpcm maps the selected video first and the selected audio second.
    number_, offset = readint(buf, 0)
    if number_ != 1 or len(buf) < offset + 3:
        return None
    return (base + int.from_bytes(buf[offset : offset + 2], "big", signed=True), bool(buf[offset + 2] & 128))


def remap_cluster(buf, origin):
    stamp = None
    key = None
    payload = []
    view = memoryview(buf)
    for tag, start, body, end in children(buf):
        if tag == CRC:
            continue
        if tag == TIMECODE:
            stamp = int.from_bytes(view[body:end], "big") + origin
            payload.append(number(TIMECODE, stamp))
            continue
        if stamp is None:
            raise InvalidMovie("Missing cluster timecode")
        if tag == 0xA3:
            found = key_time(view[body:end], stamp)
            if found and found[1]:
                key = found[0]
        if tag == 0xA0:
            candidate = None
            reference = False
            group = view[body:end]
            for sub, _, s, e in children(group):
                if sub == 0xA1:
                    candidate = key_time(group[s:e], stamp)
                if sub == 0xFB:
                    reference = True
            if candidate and not reference:
                key = candidate[0]
        payload.append(view[start:end])
    if stamp is None:
        raise InvalidMovie("Empty cluster")
    return key, element(CLUSTER, b"".join(payload))


def padding(size):
    if size < 9:
        raise InvalidMovie("Indexed span overflow")
    yield b"\xec" + vint(size - 9, 8)
    size -= 9
    while size:
        n = min(size, len(ZERO))
        yield ZERO[:n]
        size -= n


def playback_index(index):
    """Reduce per-frame input cue tables to nearby, genuine random access points."""
    if len(index.points) <= 20000:
        return index
    interval = max(1000, (index.duration_ms + 17999) // 18000)
    trimmed = [index.points[0]]
    for point in index.points[1:]:
        if (
            point.time_ms - trimmed[-1].time_ms >= interval
            and point.cluster_offset > trimmed[-1].cluster_offset
        ):
            trimmed.append(point)
    return replace(index, points=tuple(trimmed))


def make_grid(index, channels):
    """Allow room for the source video, selected subtitle and uncompressed 24-bit PCM."""
    pts = index.points
    if not 2 <= len(pts) <= 32000 or pts[0].time_ms > 250 or not 500 <= index.duration_ms <= 43200000:
        raise InvalidMovie("Unusable timeline")
    if index.codec_id not in ("V_MPEG4/ISO/AVC", "V_MPEGH/ISO/HEVC", "V_AV1", "V_VP9", "V_MPEG2"):
        raise InvalidMovie("Unsupported video codec for direct seeking")
    times = [p.time_ms for p in pts] + [index.duration_ms]
    offsets = [p.cluster_offset + (p.relative_offset or 0) for p in pts] + [index.segment_end]
    starts = [0]
    for i in range(len(pts)):
        delta = times[i + 1] - times[i]
        video = offsets[i + 1] - offsets[i]
        if not 1 <= delta <= 60000 or not 0 < video <= 768 * 1024 * 1024:
            raise InvalidMovie("Ambiguous cue span")
        # Include FLAC headers, timestamp reordering at B-frames, and an audio pack
        # at each boundary. Only the Void bytes actually read by Kodi are generated.
        budget = video + video // 100 + delta * 48 * channels * 3 + delta * 32 + 384 * 1024
        starts.append(starts[-1] + ((budget + 4095) // 4096) * 4096)
    return times, starts


def make_header(headers, times, starts):
    data = headers[INFO]
    fields = {t: data[b:e] for t, _, b, e in children(data) if t not in (CRC, DURATION)}
    if int.from_bytes(fields.get(SCALE, b"\x0fB@"), "big") != 1000000:
        raise InvalidMovie("Output timebase must be one millisecond")
    fields[DURATION] = struct.pack(">d", float(times[-1]))
    prefix = element(INFO, b"".join(element(t, x) for t, x in fields.items())) + element(
        TRACKS, headers[TRACKS]
    )
    if CHAPTERS in headers:
        prefix += element(CHAPTERS, headers[CHAPTERS])
    if ATTACHMENTS in headers:
        prefix += element(ATTACHMENTS, headers[ATTACHMENTS])

    def cues(position):
        points = (
            element(0xBB, number(0xB3, t) + element(0xB7, number(0xF7, 1) + number(0xF1, position + off, 8)))
            for t, off in zip(times[:-1], starts)
        )
        return element(CUES, b"".join(points))

    cue_bytes = cues(len(prefix) + len(cues(0)))
    size = len(prefix) + len(cue_bytes) + starts[-1]
    return element(EBML, headers[EBML]) + identifier(SEGMENT) + vint(size, 8) + prefix + cue_bytes


class Movie:
    """Bounded cue table plus a small rolling byte cache per listening session."""

    def __init__(self, meta, open_pipeline, inspect, read_start, channels, level_fd=None):
        self.meta = meta
        self.new_pipeline = open_pipeline
        self.inspect = inspect
        self.read_start = read_start
        self.level_fd = level_fd
        self.index = playback_index(cue_index.read_index(meta["path"], meta["video_index"]))
        if abs(self.index.duration_ms - meta["duration"]) > 2000:
            raise InvalidMovie("The Kodi and Matroska durations differ")
        self.times, self.grid = make_grid(self.index, channels)
        self.stack = None
        self.lock = threading.RLock()
        self.parts = deque()
        self.serial = 0
        self.failed = False
        self.closed = False
        self.started = threading.Event()
        self.restarts = []
        self.processes = []
        try:
            headers = self.open_at(0)
            self.header = make_header(headers, self.times, self.grid)
            self.length = len(self.header) + self.grid[-1]
            self.cursor = self.base = 0
        except BaseException:
            self.close()
            raise

    def open_at(self, index):
        if self.stack:
            self.processes = []
            self.stack.close()
        self.stack = contextlib.ExitStack()
        meta = dict(
            self.meta, indexed_mux=True, volume=self.meta.get("reference_level", self.meta["volume"])
        )
        requested = anchor = 0
        if index:
            cue = self.index.points[index]
            with open(meta["path"], "rb") as source:
                cue_index.checked_cluster_payload(source, self.index, cue)
            span = self.times[index + 1] - cue.time_ms
            # HEVC reorder preroll can exceed the gap between two adjacent cues.
            # Prefer a directly verifiable anchor. If only an earlier keyframe
            # is reachable, decode forward continuously to the requested cue.
            earlier = None
            probes = (min(250, span // 2), 125, 8, 0)
            deadline = time.monotonic() + 7
            for extra in dict.fromkeys(probes):
                remaining = deadline - time.monotonic()
                if remaining < 0.1:
                    break
                requested = min(self.times[-1] - 1, cue.time_ms + extra)
                try:
                    layout, anchor = self.inspect(
                        Path(meta["path"]),
                        meta["track"],
                        meta["video_index"],
                        requested,
                        meta["channels"],
                        expected_codec=meta.get("source_codec"),
                        probe_timeout=min(3.5, remaining),
                    )
                except (MissingKeyframe, subprocess.TimeoutExpired):
                    continue
                if layout != meta["layout"]:
                    raise InvalidMovie("The audio layout changed")
                if abs(anchor - cue.time_ms) <= 10:
                    earlier = (requested, anchor)
                    break
                if 0 < cue.time_ms - anchor <= 8000 and (not earlier or anchor > earlier[1]):
                    earlier = (requested, anchor)
            if not earlier:
                raise InvalidMovie("FFmpeg did not return a nearby keyframe")
            requested, anchor = earlier
        meta.update(requested=requested, anchor=anchor)
        stream, processes = self.stack.enter_context(self.new_pipeline(meta, self.level_fd))
        self.processes = processes
        reader = Reader(stream, self.read_start(stream, processes))
        headers, initial = split_header(reader)
        self.parts.clear()
        self.cursor = self.base = self.grid[index]
        self.restarts.append(index)
        if len(self.restarts) > 32:
            del self.restarts[:-32]
        self.records = self.generate(index, anchor, reader, initial)
        return headers

    def generate(self, index, origin, reader, initial):
        def cluster_data():
            yield initial
            for tag, buf in reader.elements():
                if tag == CLUSTER:
                    yield buf

        size = 0
        have_key = False
        preroll = index > 0 and origin < self.times[index] - 10
        for raw in cluster_data():
            key, packet = remap_cluster(raw, origin)
            if preroll:
                if key is None or key < self.times[index] - 3:
                    continue
                if abs(key - self.times[index]) > 10:
                    raise InvalidMovie("The indexed keyframe was missing after preroll")
                preroll = False
            if key is not None:
                if have_key and index + 1 < len(self.times) - 1 and key >= self.times[index + 1] - 3:
                    if abs(key - self.times[index + 1]) > 40:
                        raise InvalidMovie("The source keyframe index was incomplete")
                    yield from padding(self.grid[index + 1] - self.grid[index] - size)
                    size = 0
                    index += 1
                    have_key = False
                if not have_key and abs(key - self.times[index]) > 40:
                    raise InvalidMovie("Keyframe and cue timestamps disagree")
                have_key = True
            size += len(packet)
            if size + 9 > self.grid[index + 1] - self.grid[index]:
                raise InvalidMovie("Video data exceeds the indexed span")
            yield packet
        if not have_key or index != len(self.times) - 2:
            raise InvalidMovie("The title ended before its last indexed frame")
        if any(p.poll() not in (0, None) for p in self.processes):
            raise InvalidMovie("Playback failed")
        yield from padding(self.grid[-1] - self.grid[-2] - size)

    def read(self, pos, amount, serial=None):
        with self.lock:
            if self.closed or self.failed or (serial is not None and serial != self.serial):
                return b""
            if pos < 0 or pos >= self.length or amount <= 0:
                return b""
            amount = min(65536, amount, self.length - pos)
            if pos < len(self.header):
                return self.header[pos : pos + amount]
            start = pos - len(self.header)
            try:
                index = bisect_right(self.grid, start) - 1
                here = bisect_right(self.grid, self.cursor) - 1
                # Jump directly to the requested GOP for unrelated ranges. If the
                # caller skips a Void, keep the current native DSP process running.
                if start < self.base or (
                    start > self.cursor and (index > here + 1 or start - self.cursor > WINDOW)
                ):
                    self.open_at(index)
                while start >= self.cursor:
                    record = next(self.records)
                    self.parts.append((self.cursor, record))
                    self.cursor += len(record)
                    while self.parts and self.cursor - self.parts[0][0] > WINDOW and len(self.parts) > 1:
                        self.parts.popleft()
                    self.base = self.parts[0][0]
                # Use the newest part first. Most reads need only one lookup.
                for offset, record in reversed(self.parts):
                    if offset <= start < offset + len(record):
                        relative = start - offset
                        return record[relative : relative + amount]
                raise InvalidMovie("Unavailable cue window")
            except Exception:
                self.failed = True
                raise

    def error(self):
        with self.lock:
            return self.failed or any(p.poll() not in (None, 0) for p in self.processes)

    def close(self):
        with self.lock:
            self.closed = True
            if self.stack:
                self.stack.close()
            self.parts.clear()


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_HEAD(self):
        self.send_movie(False)

    def do_GET(self):
        self.send_movie(True)

    def send_movie(self, with_body):
        if self.path != self.server.route:
            return self.send_error(404)
        movie = self.server.movie
        size = movie.length
        start, end = 0, size
        raw = self.headers.get("Range")
        if raw is not None:
            m = re.fullmatch(r"bytes=(\d{1,17})-(\d{0,17})", raw)
            if not m:
                return self.send_error(416)
            start = int(m[1])
            if m[2]:
                end = min(end, int(m[2]) + 1)
            if start >= end:
                return self.send_error(416)
        self.send_response(206 if raw else 200)
        self.send_header("Content-Type", "video/x-matroska")
        self.send_header("Content-Length", str(end - start))
        self.send_header("Accept-Ranges", "bytes")
        if raw is not None:
            self.send_header("Content-Range", f"bytes {start}-{end - 1}/{size}")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        if not with_body:
            return
        self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 256 * 1024)
        self.connection.settimeout(None)
        with movie.lock:
            movie.serial += 1
            serial = movie.serial
            movie.started.set()
        try:
            while start < end:
                block = movie.read(start, end - start, serial)
                if not block:
                    break
                self.wfile.write(block)
                start += len(block)
        except (OSError, ValueError, StopIteration):
            pass
