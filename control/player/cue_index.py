"""Read one Matroska video track's on-disk cue index without decoding media."""

from dataclasses import dataclass
import math
import os
from pathlib import Path
import stat
import struct
import subprocess

HELPER = Path(__file__).with_name("cuepoints")


_EBML = 0x1A45DFA3
_SEGMENT = 0x18538067
_SEEK_HEAD = 0x114D9B74
_INFO = 0x1549A966
_TRACKS = 0x1654AE6B
_CUES = 0x1C53BB6B
_CLUSTER = 0x1F43B675

_TABLE_LIMITS = {_SEEK_HEAD: 64 * 1024, _INFO: 1024 * 1024, _TRACKS: 8 * 1024 * 1024, _CUES: 24 * 1024 * 1024}
_REQUIRED = {_INFO, _TRACKS, _CUES}
_MAX_ROOT_SCAN = 2048
_MAX_SEEK_HEADS = 8
_MAX_CUES = 1_000_000
_MAX_SELECTED_CUES = 262_144
_MAX_CUE_TRACKS = 256


class IndexError(ValueError):
    """The file has no usable bounded Matroska seek index."""


@dataclass(frozen=True, slots=True)
class CuePoint:
    time_ms: int
    timestamp_ns: int
    cluster_offset: int
    relative_offset: int | None
    cue_offset: int


@dataclass(frozen=True, slots=True)
class MatroskaIndex:
    file_size: int
    segment_start: int
    segment_end: int
    timestamp_scale_ns: int
    duration_ms: int
    track_number: int
    codec_id: str
    points: tuple[CuePoint, ...]


@dataclass(frozen=True, slots=True)
class _Element:
    tag: int
    offset: int
    body: int
    end: int
    unknown_size: bool


def _vint(source, bound, *, identifier=False):
    position = source.tell()
    if position >= bound:
        raise IndexError("Truncated EBML element header.")
    first = source.read(1)
    if not first or first == b"\x00":
        raise IndexError("Invalid EBML element header.")
    width = 9 - first[0].bit_length()
    if width > (4 if identifier else 8) or position + width > bound:
        raise IndexError("Invalid EBML integer width.")
    following = source.read(width - 1)
    if len(following) != width - 1:
        raise IndexError("Truncated EBML integer.")
    value = int.from_bytes(first + following, "big")
    if identifier:
        return value, False
    value &= (1 << (7 * width)) - 1
    return value, value == (1 << (7 * width)) - 1


def _element(source, offset, bound):
    if offset < 0 or offset >= bound:
        raise IndexError("EBML element offset is outside its parent.")
    source.seek(offset)
    tag, _ = _vint(source, bound, identifier=True)
    size, unknown = _vint(source, bound)
    body = source.tell()
    end = bound if unknown else body + size
    if end > bound:
        raise IndexError("EBML element extends past its parent.")
    return _Element(tag, offset, body, end, unknown)


def _children(source, parent, limit=1024):
    if parent.unknown_size:
        raise IndexError("Unknown-size Matroska metadata is unsupported.")
    offset = parent.body
    for _ in range(limit):
        if offset == parent.end:
            return
        child = _element(source, offset, parent.end)
        if child.unknown_size:
            raise IndexError("Unknown-size Matroska metadata child.")
        yield child
        offset = child.end
    if offset != parent.end:
        raise IndexError("Matroska metadata contains too many child elements.")


def _bytes(source, element, maximum):
    size = element.end - element.body
    if size > maximum:
        raise IndexError("Matroska metadata field exceeds its size limit.")
    source.seek(element.body)
    payload = source.read(size)
    if len(payload) != size:
        raise IndexError("Matroska metadata field is truncated.")
    return payload


def _uint(source, element):
    return int.from_bytes(_bytes(source, element, 8), "big")


def _float(source, element):
    data = _bytes(source, element, 8)
    if len(data) == 4:
        return struct.unpack(">f", data)[0]
    if len(data) == 8:
        return struct.unpack(">d", data)[0]
    raise IndexError("Invalid Matroska floating-point field.")


def _check_table(table):
    if table.unknown_size or table.end - table.body > _TABLE_LIMITS[table.tag]:
        raise IndexError("Matroska metadata table exceeds its size limit.")


def _find_segment(source, length):
    header = _element(source, 0, length)
    if header.tag != _EBML or header.unknown_size or header.end - header.body > 4096:
        raise IndexError("The file has no supported EBML header.")
    doc_type = next((field for field in _children(source, header) if field.tag == 0x4282), None)
    if doc_type is None or _bytes(source, doc_type, 16) not in (b"matroska", b"webm"):
        raise IndexError("The file is not Matroska.")

    offset = header.end
    for _ in range(128):
        if offset >= length:
            break
        top = _element(source, offset, length)
        if top.tag == _SEGMENT:
            return top
        if top.unknown_size:
            break
        offset = top.end
    raise IndexError("The file has no readable Matroska Segment.")


def _seek_entries(source, head):
    _check_table(head)
    for entry in _children(source, head):
        if entry.tag != 0x4DBB:
            continue
        tag = position = None
        for field in _children(source, entry):
            if field.tag == 0x53AB:
                tag = int.from_bytes(_bytes(source, field, 4), "big")
            elif field.tag == 0x53AC:
                position = _uint(source, field)
        if tag in _REQUIRED | {_SEEK_HEAD} and position is not None:
            yield tag, position


def _tables(source, segment):
    tables = {}
    head_offsets = set()

    def follow(head):
        if head.offset in head_offsets:
            return
        if len(head_offsets) >= _MAX_SEEK_HEADS:
            raise IndexError("Matroska contains too many linked SeekHeads.")
        head_offsets.add(head.offset)
        for tag, relative in _seek_entries(source, head):
            if tag in tables:
                continue
            destination = _element(source, segment.body + relative, segment.end)
            if destination.tag != tag:
                raise IndexError("Matroska SeekHead points to the wrong metadata element.")
            if tag == _SEEK_HEAD:
                follow(destination)
            else:
                _check_table(destination)
                tables[tag] = destination

    offset = segment.body
    for _ in range(_MAX_ROOT_SCAN):
        if offset >= segment.end:
            break
        element = _element(source, offset, segment.end)
        if element.tag in _REQUIRED and element.tag not in tables:
            _check_table(element)
            tables[element.tag] = element
        elif element.tag == _SEEK_HEAD:
            follow(element)
        if _REQUIRED <= tables.keys():
            return tables
        if element.unknown_size:
            break
        offset = element.end

    raise IndexError("The bounded Matroska scan did not find Info, Tracks and Cues.")


def _timeline(source, info):
    scale, duration = 1_000_000, None
    for field in _children(source, info):
        if field.tag == 0x2AD7B1:
            scale = _uint(source, field)
        elif field.tag == 0x4489:
            duration = _float(source, field)
    if not 1 <= scale <= 1_000_000_000:
        raise IndexError("Matroska TimestampScale is unsupported.")
    if duration is None or not math.isfinite(duration) or not 1 <= duration * scale <= (1 << 63) - 1:
        raise IndexError("Matroska Info does not contain a usable duration.")
    return scale, round(duration * scale / 1_000_000)


def _video_track(source, tracks, video_ordinal):
    remaining = video_ordinal
    numbers = set()
    selected = None
    for entry in _children(source, tracks):
        if entry.tag != 0xAE:
            continue
        fields = {field.tag: field for field in _children(source, entry)}
        number = _uint(source, fields[0xD7]) if 0xD7 in fields else 0
        kind = _uint(source, fields[0x83]) if 0x83 in fields else 0
        if not number or number in numbers:
            raise IndexError("Matroska contains an invalid or duplicate track number.")
        numbers.add(number)
        if kind != 1:
            continue
        if remaining:
            remaining -= 1
        elif selected is None:
            try:
                codec_id = _bytes(source, fields[0x86], 127).decode("ascii")
            except (KeyError, UnicodeError):
                raise IndexError("Matroska video track has no supported CodecID.") from None
            if not codec_id.startswith("V_"):
                raise IndexError("Matroska video track has an invalid CodecID.")
            if (
                0x23314F in fields
                and _float(source, fields[0x23314F]) != 1.0
                or 0x537F in fields
                and any(_bytes(source, fields[0x537F], 8))
            ):
                raise IndexError("Matroska video track uses a custom timestamp transform.")
            selected = number, codec_id
    if selected is None:
        raise IndexError("The selected Matroska video track was not found.")
    return selected


def _track_position(source, cue_track):
    values = {}
    for field in _children(source, cue_track):
        if field.tag in (0xF7, 0xF1, 0xF0):
            if field.tag in values:
                raise IndexError("Duplicate field in Matroska CueTrackPositions.")
            values[field.tag] = _uint(source, field)
    return values.get(0xF7), values.get(0xF1), values.get(0xF0)


def _raw_points(source, cues, track):
    if HELPER.is_file():
        payload = _bytes(source, cues, _TABLE_LIMITS[_CUES])
        try:
            records = subprocess.run(
                [str(HELPER), str(track)],
                input=payload,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                check=True,
                timeout=3,
            ).stdout
        except (OSError, subprocess.SubprocessError):
            raise IndexError("Cannot read the selected Matroska cue table.") from None
        if len(records) % 32 or len(records) > _MAX_SELECTED_CUES * 32:
            raise IndexError("Invalid cue table.")
        for timestamp, cluster, relative, offset in struct.iter_unpack("<QQQQ", records):
            if not 0 <= offset < len(payload):
                raise IndexError("Invalid cue position.")
            yield (
                timestamp,
                cluster,
                (None if relative == 0xFFFFFFFFFFFFFFFF else relative),
                cues.body + offset,
            )
        return

    cue_count = 0
    for cue in _children(source, cues, limit=_MAX_CUES + 1024):
        if cue.tag != 0xBB:
            continue
        cue_count += 1
        if cue_count > _MAX_CUES:
            raise IndexError("Matroska contains too many CuePoints.")
        timestamp = None
        position = None
        track_count = 0
        for field in _children(source, cue):
            if field.tag == 0xB3:
                if timestamp is not None:
                    raise IndexError("Duplicate CueTime in Matroska CuePoint.")
                timestamp = _uint(source, field)
            elif field.tag == 0xB7:
                track_count += 1
                if track_count > _MAX_CUE_TRACKS:
                    raise IndexError("Matroska CuePoint contains too many tracks.")
                number, cluster, relative = _track_position(source, field)
                if number == track:
                    if position is not None or cluster is None:
                        raise IndexError("Invalid selected-video position in Matroska CuePoint.")
                    position = cluster, relative
        if position is None:
            continue
        if timestamp is None:
            raise IndexError("Selected-video Matroska CuePoint has no CueTime.")
        yield timestamp, position[0], position[1], cue.offset


def _cue_points(source, cues, segment, scale, duration_ms, track):
    points = []
    for timestamp, cluster, relative_offset, offset in _raw_points(source, cues, track):
        ns = timestamp * scale
        time_ms = ns // 1_000_000
        cluster_offset = segment.body + cluster
        if time_ms > duration_ms or cluster_offset + 5 > segment.end:
            raise IndexError("Selected-video Matroska cue is outside the Segment timeline or byte bounds.")
        if relative_offset is not None and cluster_offset + 5 + relative_offset >= segment.end:
            raise IndexError("Selected-video Matroska relative cue offset is outside the Segment.")
        if len(points) >= _MAX_SELECTED_CUES:
            raise IndexError("The selected video has too many cue points.")
        points.append(CuePoint(time_ms, ns, cluster_offset, relative_offset, offset))

    if not points:
        raise IndexError("The selected video track has no Matroska CuePoints.")
    points.sort(key=lambda point: (point.timestamp_ns, point.cluster_offset, point.relative_offset or 0))
    for first, second in zip(points, points[1:]):
        if first.timestamp_ns == second.timestamp_ns or first.cluster_offset > second.cluster_offset:
            raise IndexError("Selected-video Matroska cues do not form an unambiguous forward index.")
    return tuple(points)


def read_index(path: str | Path, video_ordinal: int = 0) -> MatroskaIndex:
    """Return the selected file-order video track's indexed keyframes.

    Times use the Segment timeline, and byte offsets are absolute within the
    file except relative_offset, which is relative to the Cluster data.
    """
    if type(video_ordinal) is not int or video_ordinal < 0:
        raise IndexError("The video track ordinal must be a nonnegative integer.")
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    with os.fdopen(fd, "rb", buffering=64 * 1024) as source:
        attributes = os.fstat(source.fileno())
        if not stat.S_ISREG(attributes.st_mode):
            raise IndexError("The source must be a regular Matroska file.")
        segment = _find_segment(source, attributes.st_size)
        tables = _tables(source, segment)
        scale, duration = _timeline(source, tables[_INFO])
        track, codec = _video_track(source, tables[_TRACKS], video_ordinal)
        points = _cue_points(source, tables[_CUES], segment, scale, duration, track)
        index = MatroskaIndex(
            attributes.st_size, segment.body, segment.end, scale, duration, track, codec, points
        )
        _validated_cluster(source, index, points[0])
        if points[-1].cluster_offset != points[0].cluster_offset:
            _validated_cluster(source, index, points[-1])
        completed = os.fstat(source.fileno())
        if (attributes.st_size, attributes.st_mtime_ns) != (completed.st_size, completed.st_mtime_ns):
            raise IndexError("The Matroska file changed while reading its index.")
        return index


def _validated_cluster(source, index, point):
    if not index.segment_start <= point.cluster_offset < index.segment_end:
        raise IndexError("Cue position is outside the indexed Segment.")
    cluster = _element(source, point.cluster_offset, index.segment_end)
    if cluster.tag != _CLUSTER:
        raise IndexError("Matroska cue does not point to a Cluster.")
    if point.relative_offset is not None and not 0 <= point.relative_offset < cluster.end - cluster.body:
        raise IndexError("Matroska relative cue offset is outside the Cluster.")
    return cluster


def checked_cluster_payload(source, index: MatroskaIndex, point: CuePoint) -> int:
    """Validate one cue's Cluster header and return its absolute data offset.

    Pass an already opened source file. For a CueRelativePosition, add the
    cue's relative_offset to the returned offset to locate its Block.
    """
    if os.fstat(source.fileno()).st_size != index.file_size:
        raise IndexError("The Matroska file size changed after indexing.")
    return _validated_cluster(source, index, point).body
