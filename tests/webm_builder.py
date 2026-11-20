from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

FIXTURES = Path(__file__).resolve().parent / "unit" / "domain" / "audio_fixtures"
UNKNOWN = b"\x01\xff\xff\xff\xff\xff\xff\xff"
EBML_HEADER = bytes.fromhex("1a45dfa3") + b"\x84\x42\x82\x81\x01"
CELT_20_MS = b"\x98"
CELT_120_MS = b"\x83\x30"


def size_of(length: int) -> bytes:
    if length < 0x7F:
        return bytes([0x80 | length])
    if length < 0x3FFF:
        return (0x4000 | length).to_bytes(2, "big")
    if length < 0x1FFFFF:
        return (0x200000 | length).to_bytes(3, "big")
    if length < 0x0FFFFFFF:
        return (0x10000000 | length).to_bytes(4, "big")
    return (0x0100000000000000 | length).to_bytes(8, "big")


def element(element_id: str, payload: bytes, *, unknown: bool = False) -> bytes:
    return bytes.fromhex(element_id) + (UNKNOWN if unknown else size_of(len(payload))) + payload


def number(value: int) -> bytes:
    return value.to_bytes(max(1, (value.bit_length() + 7) // 8), "big")


def void(length: int) -> bytes:
    return bytes.fromhex("ec") + size_of(length) + bytes(length)


def block(packet: bytes, *, track: int = 1, offset: int = 0, flags: int = 0) -> bytes:
    body = bytes([0x80 | track]) + offset.to_bytes(2, "big", signed=True) + bytes([flags]) + packet
    return element("a3", body)


def track_entry(number_: int = 1, codec: bytes = b"A_OPUS") -> bytes:
    return element("ae", element("d7", number(number_)) + element("86", codec))


@dataclass
class WebM:
    clusters: list[tuple[int, list[bytes]]] = field(default_factory=list)
    codec: bytes = b"A_OPUS"
    tracks: int = 1
    scale: int | None = None
    unknown_sizes: bool = False
    padding: int = 0

    def build(self) -> bytes:
        info = element("1549a966", element("2ad7b1", number(self.scale))) if self.scale else b""
        entries = b"".join(track_entry(index + 1, self.codec) for index in range(self.tracks))
        body = info + element("1654ae6b", entries)
        for timecode, blocks in self.clusters:
            body += element(
                "1f43b675",
                element("e7", number(timecode) if timecode else b"\x00") + b"".join(blocks),
                unknown=self.unknown_sizes,
            )
        if self.padding:
            body += void(self.padding)
        return EBML_HEADER + element("18538067", body, unknown=self.unknown_sizes)


def clip(packets: int, packet: bytes = CELT_20_MS, *, flags: int = 0, **options: object) -> bytes:
    blocks = [block(packet, flags=flags) for _ in range(packets)]
    return WebM(clusters=[(0, blocks)], **options).build()  # type: ignore[arg-type]


def clip_of_length(milliseconds: int) -> bytes:
    return WebM(clusters=[(milliseconds, [block(CELT_20_MS)])]).build()


def padded_to(size: int, milliseconds: int = 3000) -> bytes:
    padding = max(size - len(clip_of_length(milliseconds)), 0)
    for _ in range(4):
        built = WebM(clusters=[(milliseconds, [block(CELT_20_MS)])], padding=padding).build()
        if len(built) == size:
            return built
        padding += size - len(built)
    raise AssertionError("cannot pad exactly")
