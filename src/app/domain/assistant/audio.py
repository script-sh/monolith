from __future__ import annotations

import re
import unicodedata
from enum import StrEnum
from typing import Final

from src.app.domain.assistant.errors import AudioUnreadableError, UnsupportedAudioError

MAX_AUDIO_BYTES: Final = 10_485_760
MAX_AUDIO_MS: Final = 120_000
AUDIO_TOLERANCE_MS: Final = 1_000
MIN_AUDIO_MS: Final = 500
MAX_PACKETS: Final = 20_000
MAX_ELEMENTS: Final = 200_000

_EBML_SIGNATURE: Final = b"\x1a\x45\xdf\xa3"
_DEFAULT_TIMECODE_SCALE: Final = 1_000_000
_MAX_OPUS_PACKET_US: Final = 120_000

_SEGMENT: Final = 0x18538067
_CLUSTER: Final = 0x1F43B675
_BLOCK_GROUP: Final = 0xA0
_TRACKS: Final = 0x1654AE6B
_TRACK_ENTRY: Final = 0xAE
_INFO: Final = 0x1549A966
_TIMECODE_SCALE: Final = 0x2AD7B1
_CLUSTER_TIMECODE: Final = 0xE7
_SIMPLE_BLOCK: Final = 0xA3
_BLOCK: Final = 0xA1
_TRACK_NUMBER: Final = 0xD7
_CODEC_ID: Final = 0x86
_AUDIO: Final = 0xE1
_RECORDER_FLAGS: Final = frozenset({0x9C, 0x88, 0x22B59C})
_TRACK_CHILDREN: Final = (
    frozenset({_TRACK_NUMBER, 0x73C5, 0x83, _CODEC_ID, 0x63A2, 0x56AA, 0x56BB, _AUDIO})
    | _RECORDER_FLAGS
)
_OPENED: Final = frozenset({_SEGMENT, _CLUSTER, _BLOCK_GROUP, _TRACKS, _TRACK_ENTRY, _INFO})
_READ: Final = _OPENED | {
    _SIMPLE_BLOCK,
    _BLOCK,
    _CLUSTER_TIMECODE,
    _TIMECODE_SCALE,
    _TRACK_NUMBER,
    _CODEC_ID,
}
_UNBOUNDED: Final = frozenset({_SEGMENT, _CLUSTER})
_OPUS: Final = b"A_OPUS"

_VINT_LENGTH: Final = tuple(
    next((width for width in range(1, 9) if value & (0x100 >> width)), 0) for value in range(256)
)
_SILK_US: Final = (10_000, 20_000, 40_000, 60_000)
_HYBRID_US: Final = (10_000, 20_000)
_CELT_US: Final = (2_500, 5_000, 10_000, 20_000)


class AudioContainer(StrEnum):
    WEBM = "webm"

    @property
    def extension(self) -> str:
        return self.value

    @property
    def essence(self) -> str:
        return _ESSENCE[self]

    @property
    def signature(self) -> bytes:
        return _EBML_SIGNATURE


_ESSENCE: Final = {AudioContainer.WEBM: "audio/webm"}


def container_of(content_type: str, head: bytes) -> AudioContainer:
    essence = content_type.split(";", 1)[0].strip().lower()
    for container in AudioContainer:
        if essence == container.essence and head.startswith(container.signature):
            return container
    raise UnsupportedAudioError


def measure(data: bytes, container: AudioContainer) -> int:
    if container is AudioContainer.WEBM:
        return _measure_webm(data)
    raise UnsupportedAudioError


def _unreadable() -> AudioUnreadableError:
    return AudioUnreadableError()


def opus_packet_us(packet: bytes) -> int:
    if not packet:
        raise _unreadable()
    toc = packet[0]
    config = toc >> 3
    if config < 12:
        frame = _SILK_US[config & 3]
    elif config < 16:
        frame = _HYBRID_US[config & 1]
    else:
        frame = _CELT_US[config & 3]
    code = toc & 3
    if code == 0:
        return frame
    if code != 3:
        return frame * 2
    if len(packet) < 2:
        raise _unreadable()
    count = packet[1] & 0x3F
    total = frame * count
    if count == 0 or total > _MAX_OPUS_PACKET_US:
        raise _unreadable()
    return total


def _measure_webm(data: bytes) -> int:
    size = len(data)
    position = 0
    elements = 0
    packets = 0
    packet_us = 0
    scale = _DEFAULT_TIMECODE_SCALE
    cluster_ticks = 0
    last_tick = 0
    tracks = 0
    codec_ok = False
    declared_track: int | None = None
    block_tracks: set[int] = set()
    segment_seen = False
    track_end = 0
    while position < size:
        elements += 1
        if elements > MAX_ELEMENTS:
            raise _unreadable()
        lead = data[position]
        id_length = _VINT_LENGTH[lead]
        if not 1 <= id_length <= 4:
            raise _unreadable()
        id_end = position + id_length
        if id_end >= size:
            raise _unreadable()
        element_id = lead if id_length == 1 else int.from_bytes(data[position:id_end], "big")
        lead = data[id_end]
        length = _VINT_LENGTH[lead]
        if length == 1:
            start = id_end + 1
            value = lead & 0x7F
            unknown = value == 0x7F
        elif length == 0:
            raise _unreadable()
        else:
            start = id_end + length
            if start > size:
                raise _unreadable()
            value = int.from_bytes(data[id_end:start], "big") & ((1 << (7 * length)) - 1)
            unknown = value == (1 << (7 * length)) - 1
        if unknown:
            if element_id not in _UNBOUNDED:
                raise _unreadable()
            end = start
        else:
            end = start + value
            if end > size:
                raise _unreadable()
        if position < track_end and element_id not in _TRACK_CHILDREN:
            raise UnsupportedAudioError
        if element_id not in _READ:
            position = end
            continue
        if element_id in _OPENED:
            if element_id == _SEGMENT:
                segment_seen = True
            elif element_id == _CLUSTER:
                cluster_ticks = 0
            elif element_id == _TRACK_ENTRY:
                tracks += 1
                track_end = end
            position = start
            continue
        position = end
        if element_id in (_SIMPLE_BLOCK, _BLOCK):
            number, offset, packet = _block(data, start, end)
            block_tracks.add(number)
            packets += 1
            if packets > MAX_PACKETS:
                raise _unreadable()
            packet_us += opus_packet_us(packet)
            tick = cluster_ticks + offset
            if tick > last_tick:
                last_tick = tick
        elif element_id == _CLUSTER_TIMECODE:
            cluster_ticks = _unsigned(data, start, end)
            if cluster_ticks > last_tick:
                last_tick = cluster_ticks
        elif element_id == _TIMECODE_SCALE:
            scale = _unsigned(data, start, end)
            if scale == 0:
                raise _unreadable()
        elif element_id == _TRACK_NUMBER:
            declared_track = _unsigned(data, start, end)
        elif element_id == _CODEC_ID:
            codec_ok = data[start:end].rstrip(b"\x00") == _OPUS
    if not segment_seen or tracks != 1 or not codec_ok:
        raise _unreadable()
    if block_tracks and block_tracks != {declared_track}:
        raise _unreadable()
    from_packets = -(-packet_us // 1000)
    from_timestamps = -(-(last_tick * scale) // 1_000_000)
    return max(from_packets, from_timestamps)


def _unsigned(data: bytes, start: int, end: int) -> int:
    if not 1 <= end - start <= 8:
        raise _unreadable()
    return int.from_bytes(data[start:end], "big")


def _block(data: bytes, start: int, end: int) -> tuple[int, int, bytes]:
    if end - start < 4:
        raise _unreadable()
    lead = data[start]
    length = 1
    mask = 0x80
    while length <= 8 and not lead & mask:
        length += 1
        mask >>= 1
    header = start + length
    if length > 8 or header + 3 > end:
        raise _unreadable()
    number = int.from_bytes(data[start:header], "big") & ((1 << (7 * length)) - 1)
    offset = int.from_bytes(data[header : header + 2], "big", signed=True)
    flags = data[header + 2]
    if flags & 0x06:
        raise _unreadable()
    return number, offset, data[header + 3 : end]


MAX_TRANSCRIPT_CHARS: Final = 4000


AUDIO_EVENT: Final = re.compile(r"\[[^\W\d_][^\W\d]{2,}(?: [^\W\d]+){0,4}\]")


def clean_transcript(raw: str) -> str:
    raw = AUDIO_EVENT.sub(" ", raw)
    kept = "".join(
        " " if char == "\t" else char
        for char in raw
        if char == "\n" or char == "\t" or unicodedata.category(char) != "Cc"
    )
    lines = (" ".join(line.split()) for line in kept.split("\n"))
    text = "\n".join(lines).strip()
    if len(text) <= MAX_TRANSCRIPT_CHARS:
        return text
    cut = text[:MAX_TRANSCRIPT_CHARS]
    if not text[MAX_TRANSCRIPT_CHARS].isspace():
        boundary = max(cut.rfind(" "), cut.rfind("\n"))
        if boundary > 0:
            cut = cut[:boundary]
    return cut.rstrip()
