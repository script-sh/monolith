import random
from datetime import UTC, datetime, timedelta

from src.app.domain.fleet.forecast import forecast

NOW = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)


def hours(count: int, used) -> list[tuple[datetime, float]]:  # type: ignore[no-untyped-def]
    start = NOW - timedelta(hours=count - 1)
    return [(start + timedelta(hours=index), used(index)) for index in range(count)]


def test_a_steady_climb_gets_a_date_close_to_the_straight_line() -> None:
    found = forecast(hours(96, lambda index: 50 + index * 0.5 / 24 * 5), NOW)

    assert found.outlook == "filling"
    assert found.days_until_full is not None and 15.9 < found.days_until_full < 16.1
    assert found.full_at is not None and found.full_at > NOW


def test_a_flat_disk_is_steady_and_gets_no_date() -> None:
    found = forecast(hours(96, lambda _: 40.0), NOW)

    assert found.outlook == "steady" and found.full_at is None


def test_a_noisy_rise_is_unclear_not_a_guessed_date() -> None:
    noise = random.Random(7)
    found = forecast(hours(96, lambda index: 30 + index * 0.01 + noise.uniform(-15, 15)), NOW)

    assert found.outlook == "unclear" and found.days_until_full is None


def test_under_two_days_of_history_is_not_enough_to_say_anything() -> None:
    short = forecast(hours(47, lambda index: 60 + index * 0.1), NOW)

    assert short.outlook == "not_enough_data" and short.days_until_full is None
    assert short.used_percent is not None and 64 < short.used_percent < 65
    assert forecast([], NOW).used_percent is None


def test_a_disk_already_full_is_due_now_and_one_filling_in_years_is_steady() -> None:
    full = forecast(hours(96, lambda index: 90 + index * 0.2), NOW)
    slow = forecast(hours(96, lambda index: 10 + index * 0.0083), NOW)

    assert full.outlook == "filling" and full.days_until_full == 0.0
    assert slow.outlook == "steady"
