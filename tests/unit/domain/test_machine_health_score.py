from src.app.domain.fleet.health import WEIGHTS, Finding, HealthInputs, assess


def findings(rule: str, count: int) -> tuple[Finding, ...]:
    return tuple(Finding(rule, "security") for _ in range(count))


def test_twenty_security_updates_cost_no_more_than_the_cap_and_no_category_goes_below_zero() -> (
    None
):
    health = assess(
        HealthInputs(
            online=True,
            findings=findings("security_update", 20) + findings("public_database_port", 9),
            failed_units=9,
        )
    )

    assert health.categories["security"] == 100 - 20 - 30
    assert health.categories["reliability"] == 100 - 30
    assert min(health.categories.values()) >= 0


def test_missing_inputs_deduct_nothing_and_a_silent_machine_has_no_score() -> None:
    blind = assess(HealthInputs(online=True))
    silent = assess(HealthInputs(online=False, findings=findings("security_update", 3)))

    assert blind.score == 100
    assert blind.coverage == 0.0
    assert silent.score is None
    assert silent.grade == "unknown"


def test_the_weights_sum_to_one_hundred_and_a_full_disk_outweighs_a_nearly_full_one() -> None:
    nearly = assess(HealthInputs(online=True, disk_used_percent=93))
    full = assess(HealthInputs(online=True, disk_used_percent=96))

    assert sum(WEIGHTS.values()) == 100
    assert nearly.categories["performance"] == 80
    assert full.categories["performance"] == 60
