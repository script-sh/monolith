"""The link scrubber runs on every model text part inside the single assistant process, so its
cost is everyone's latency. The earlier pattern was cubic: 8 KB of `[](a` took 15 seconds."""

from __future__ import annotations

import time

import pytest

from src.app.assistant.links import REMOVED, clean_text


@pytest.mark.parametrize("hostile", ["[](a" * 16_000, "[](" + " " * 60_000, "[]( " * 16_000])
def test_a_hostile_reply_is_scrubbed_in_linear_time(hostile: str) -> None:
    started = time.perf_counter()
    clean_text(hostile)

    assert time.perf_counter() - started < 0.25


def test_a_link_with_a_title_longer_than_the_bound_is_still_neutralised() -> None:
    cleaned = clean_text('[x](//evil.example "' + "t" * 400 + '")')

    assert "evil.example" not in cleaned
    assert REMOVED in cleaned


def test_an_allowed_route_survives() -> None:
    assert clean_text("[fleet](/fleet)") == "[fleet](/fleet)"
