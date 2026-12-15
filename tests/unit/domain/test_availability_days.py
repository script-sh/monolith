from datetime import UTC, date, datetime

from src.app.domain.fleet.availability import availability

NOW = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)
LONG_AGO = datetime(2026, 1, 1, tzinfo=UTC)


def test_a_full_day_is_a_hundred_and_a_half_empty_one_is_fifty() -> None:
    found = availability({date(2026, 12, 14): 288, date(2026, 12, 13): 144}, LONG_AGO, NOW, 3)

    assert [(item.day.day, item.up_percent) for item in found.days] == [
        (13, 50.0),
        (14, 100.0),
        (15, 0.0),
    ]


def test_today_counts_only_the_hours_that_have_passed() -> None:
    found = availability({date(2026, 12, 15): 144}, LONG_AGO, NOW, 1)

    assert found.days[0].up_percent == 100.0


def test_days_before_enrolment_are_unknown_not_down_and_stay_out_of_the_overall() -> None:
    enrolled = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)

    found = availability({date(2026, 12, 14): 144, date(2026, 12, 15): 144}, enrolled, NOW, 4)

    assert [item.up_percent for item in found.days] == [None, None, 100.0, 100.0]
    assert found.overall_percent == 100.0


def test_a_duplicated_sample_cannot_push_a_day_over_a_hundred() -> None:
    found = availability({date(2026, 12, 14): 400}, LONG_AGO, NOW, 2)

    assert found.days[0].up_percent == 100.0


def test_a_machine_that_enrolled_a_minute_ago_has_nothing_to_judge_yet() -> None:
    found = availability({}, datetime(2026, 12, 15, 11, 59, tzinfo=UTC), NOW, 1)

    assert found.days[0].up_percent is None and found.overall_percent is None
