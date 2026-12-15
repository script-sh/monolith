from src.app.domain.fleet.impact import WindowStats, judge
from src.app.domain.fleet.metrics import MetricSummary


def stats(
    cpu: float, *, peak: float | None = None, buckets: int = 24, memory: float = 40.0
) -> WindowStats:
    return WindowStats(
        buckets,
        {
            "cpu": MetricSummary(cpu, peak if peak is not None else cpu, cpu),
            "memory": MetricSummary(memory, memory, memory),
        },
    )


def test_a_sustained_jump_in_cpu_is_a_regression() -> None:
    result = judge(stats(20), stats(80))

    assert result.verdict == "regressed" and result.regressed == ("cpu",)


def test_a_short_spike_moves_the_p95_but_not_the_average_so_it_is_not_blamed() -> None:
    result = judge(stats(20), stats(22, peak=90))

    assert result.verdict == "no_clear_change"


def test_a_small_machine_doubling_from_nothing_is_under_the_floor() -> None:
    assert judge(stats(2), stats(6)).verdict == "no_clear_change"


def test_too_little_history_on_either_side_is_never_a_verdict() -> None:
    assert judge(stats(20, buckets=11), stats(90)).verdict == "insufficient_data"
    assert judge(stats(20), stats(90, buckets=0)).verdict == "insufficient_data"


def test_a_metric_missing_in_one_window_is_skipped_not_guessed() -> None:
    after = WindowStats(24, {})

    assert judge(stats(20), after).verdict == "no_clear_change"


def test_memory_growth_is_judged_like_cpu() -> None:
    result = judge(stats(20, memory=30), stats(20, memory=70))

    assert result.regressed == ("memory",)
