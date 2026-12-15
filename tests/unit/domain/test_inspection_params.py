import pytest

from src.app.domain.machine_jobs.errors import InvalidJobParamsError
from src.app.domain.machine_jobs.inspections import complete

FACTS = {
    "services": [{"name": "nginx", "active": True}, {"name": "sshd.service", "active": True}],
    "disks": [{"mount": "/"}, {"mount": "/data"}],
}
DATA_ONLY = {"services": FACTS["services"], "disks": [{"mount": "/data"}]}


def test_defaults_are_written_into_the_params_because_the_signature_covers_only_what_is_sent() -> (
    None
):
    assert complete("top_processes", {}, None) == {
        "inspection": "top_processes",
        "sort": "cpu",
        "limit": 10,
    }
    assert complete("service_log", {"unit": "nginx"}, FACTS) == {
        "inspection": "service_log",
        "unit": "nginx",
        "lines": 100,
        "priority": "warning",
    }
    assert complete("disk_usage", {"path": "/data/x"}, FACTS)["depth"] == 2


@pytest.mark.parametrize(
    ("inspection", "params"),
    [
        ("top_processes", {"limit": 31}),
        ("top_processes", {"limit": True}),
        ("top_processes", {"limit": "5"}),
        ("top_processes", {"sort": "name"}),
        ("top_processes", {"shell": "id"}),
        ("process_tree", {"limit": 1}),
        ("service_log", {"unit": "nginx", "lines": 501}),
        ("service_log", {"unit": "nginx", "priority": "debug"}),
        ("disk_usage", {"path": "/data", "depth": 4}),
        ("reverse_shell", {}),
    ],
)
def test_parameters_outside_the_inspections_own_bounds_are_refused(
    inspection: str, params: dict[str, object]
) -> None:
    with pytest.raises(InvalidJobParamsError):
        complete(inspection, params, FACTS)


@pytest.mark.parametrize(
    "unit", ["--vacuum-size=1", "-f", "nginx;id", "a b", "", "../x", "apache2", None]
)
def test_a_unit_is_a_service_the_machine_reported_and_never_an_option_or_a_command(
    unit: object,
) -> None:
    with pytest.raises(InvalidJobParamsError):
        complete("service_log", {"unit": unit}, FACTS)


def test_a_unit_may_be_given_with_or_without_the_suffix_the_machine_reported() -> None:
    assert complete("service_log", {"unit": "nginx.service"}, FACTS)["unit"] == "nginx.service"
    assert complete("service_log", {"unit": "sshd"}, FACTS)["unit"] == "sshd"


def test_without_reported_facts_a_service_or_a_disk_cannot_be_chosen() -> None:
    with pytest.raises(InvalidJobParamsError):
        complete("service_log", {"unit": "nginx"}, None)
    with pytest.raises(InvalidJobParamsError):
        complete("disk_usage", {"path": "/data"}, {})


@pytest.mark.parametrize(
    "path",
    ["data", "/data/../etc", "/data/", "//data", "/data//x", "/etc", "/proc", "", "/da\x00ta"],
)
def test_a_disk_path_is_clean_absolute_and_under_a_reported_mount(path: str) -> None:
    with pytest.raises(InvalidJobParamsError):
        complete("disk_usage", {"path": path}, DATA_ONLY)
