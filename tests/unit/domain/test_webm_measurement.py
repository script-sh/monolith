from __future__ import annotations

import contextlib
import time

import pytest

from src.app.domain.assistant.audio import (
    MAX_ELEMENTS,
    MAX_PACKETS,
    AudioContainer,
    clean_transcript,
    container_of,
    measure,
)
from src.app.domain.assistant.errors import AudioUnreadableError, UnsupportedAudioError
from tests.webm_builder import (
    CELT_20_MS,
    CELT_120_MS,
    FIXTURES,
    WebM,
    block,
    clip,
    clip_of_length,
    void,
)

WEBM = AudioContainer.WEBM
SIX_SECONDS_OF_PACKETS = 300


@pytest.mark.parametrize(
    ("name", "true_ms"), [("chrome_like_3s.webm", 3200), ("firefox_like_live_4s.webm", 4100)]
)
def test_recordings_of_known_length_measure_within_sixty_milliseconds(
    name: str, true_ms: int
) -> None:
    measured = measure((FIXTURES / name).read_bytes(), WEBM)

    assert abs(measured - true_ms) <= 60


def test_packets_that_a_decoder_would_decode_count_even_when_every_timestamp_is_zero() -> None:
    assert measure(clip(7500), WEBM) == 150_000


def test_timestamps_a_decoder_would_honour_count_even_when_the_packets_are_short() -> None:
    forged = WebM(clusters=[(300_000, [block(CELT_20_MS)] * SIX_SECONDS_OF_PACKETS)]).build()

    assert measure(forged, WEBM) == 300_000


def test_a_few_bytes_can_pack_a_hundred_and_twenty_milliseconds() -> None:
    assert measure(clip(1500, CELT_120_MS), WEBM) == 180_000


def test_streamed_files_with_unknown_sizes_and_a_scaled_clock_are_measured() -> None:
    streamed = WebM(
        clusters=[(2000, [block(CELT_20_MS, offset=500)])], unknown_sizes=True, scale=2_000_000
    )

    assert measure(streamed.build(), WEBM) == 5000


def test_a_file_cut_anywhere_is_unreadable_and_says_nothing_of_its_bytes() -> None:
    whole = clip(30)

    for cut in range(len(whole) - 1, 4, -1):
        with pytest.raises(AudioUnreadableError) as refused:
            measure(whole[:cut], WEBM)
        assert str(refused.value) == "The recording could not be read."


@pytest.mark.parametrize(
    "hostile",
    [
        pytest.param(clip(3, flags=0x02), id="xiph-lacing"),
        pytest.param(clip(3, flags=0x04), id="fixed-lacing"),
        pytest.param(clip(3, flags=0x06), id="ebml-lacing"),
        pytest.param(clip(3, codec=b"A_VORBIS"), id="vorbis"),
        pytest.param(clip(3, tracks=2), id="two-tracks"),
        pytest.param(
            WebM(clusters=[(0, [block(CELT_20_MS, track=2)])]).build(), id="foreign-track"
        ),
        pytest.param(WebM(clusters=[(0, [block(b"\x9b\x00")])]).build(), id="count-byte-zero"),
        pytest.param(WebM(clusters=[(0, [block(b"\x83\x31")])]).build(), id="over-120ms"),
        pytest.param(WebM(clusters=[(0, [block(b"")])]).build(), id="empty-packet"),
        pytest.param(clip(MAX_PACKETS + 1), id="too-many-packets"),
        pytest.param(b"\x1a\x45\xdf\xa3", id="header-only"),
    ],
)
def test_what_a_decoder_would_not_decode_as_one_opus_track_is_unreadable(hostile: bytes) -> None:
    with pytest.raises(AudioUnreadableError):
        measure(hostile, WEBM)


def test_more_elements_than_the_bound_are_refused_however_small_they_are() -> None:
    crowded = clip(5, unknown_sizes=True) + bytes.fromhex("ec80") * (MAX_ELEMENTS + 1)

    with pytest.raises(AudioUnreadableError):
        measure(crowded, WEBM)


def test_the_worst_ten_mebibyte_input_is_measured_in_under_three_hundred_milliseconds() -> None:
    busiest = clip(MAX_PACKETS - 1, unknown_sizes=True) + bytes.fromhex("ec80") * (
        MAX_ELEMENTS - MAX_PACKETS - 20
    )
    flooded = clip(1, unknown_sizes=True) + void(10 * 1024 * 1024 - 1000)
    nested = clip(1, unknown_sizes=True) + bytes.fromhex("ec80") * (5 * 1024 * 1024)

    for hostile in (busiest, flooded, nested):
        started = time.perf_counter()
        with contextlib.suppress(AudioUnreadableError):
            measure(hostile, WEBM)
        assert time.perf_counter() - started < 0.3


def test_the_declared_type_and_the_signature_must_agree_before_anything_is_measured() -> None:
    mp4 = b"\x00\x00\x00\x18ftypmp42" + bytes(20)
    ebml = clip_of_length(1000)

    assert container_of("Audio/WebM; codecs=opus", ebml) is WEBM
    for declared, head in (("audio/webm", mp4), ("audio/mp4", ebml), ("audio/ogg", ebml)):
        with pytest.raises(UnsupportedAudioError):
            container_of(declared, head)


def test_a_transcript_loses_control_characters_and_is_cut_on_a_word_boundary() -> None:
    long = ("word " * 900).strip()

    assert clean_transcript("\x00\x07\x1b") == ""
    assert (
        clean_transcript("  hello \x00 \t world \n\n  next\r\nline ") == "hello world\n\nnext\nline"
    )
    cut = clean_transcript(long)
    assert len(cut) <= 4000
    assert cut.endswith("word")
    assert clean_transcript("x" * 4500) == "x" * 4000


@pytest.mark.parametrize(
    ("raw", "kept"),
    [
        ("[tone]", ""),
        ("установи утилиту ripgrep [background noise]", "установи утилиту ripgrep"),
        ("list [1, 2] and arr[0]", "list [1, 2] and arr[0]"),
        ("arr[i] stays", "arr[i] stays"),
        ("[смех] ок", "ок"),
    ],
)
def test_sound_tags_leave_the_transcript_and_short_code_brackets_stay(raw: str, kept: str) -> None:
    assert clean_transcript(raw) == kept
