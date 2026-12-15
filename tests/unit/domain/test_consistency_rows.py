import uuid

from src.app.domain.fleet.consistency import majority_version, rows_of

A, B, C = (uuid.UUID(int=n) for n in (1, 2, 3))
MEMBERS = [(A, "web-1"), (B, "web-2"), (C, "web-3")]


def test_identical_packages_are_not_reported_and_a_differing_one_names_the_odd_machine_out() -> (
    None
):
    rows = rows_of(
        MEMBERS,
        {
            "curl": {A: "7.0", B: "7.0", C: "7.0"},
            "nginx": {A: "1.24", B: "1.24", C: "1.18"},
        },
    )

    assert [row.name for row in rows] == ["nginx"]
    assert rows[0].majority == "1.24" and rows[0].off_majority == 1
    assert rows[0].cells == {A: "1.24", B: "1.24", C: "1.18"}


def test_a_package_one_machine_lacks_is_a_difference_and_shows_as_missing_there() -> None:
    rows = rows_of(MEMBERS, {"htop": {A: "3", B: "3"}})

    assert rows[0].cells[C] is None and rows[0].off_majority == 1


def test_most_disagreement_comes_first_and_a_tie_has_one_stable_majority() -> None:
    rows = rows_of(
        MEMBERS,
        {"a-lib": {A: "1", B: "1", C: "2"}, "z-lib": {A: "1", B: "2"}},
    )

    assert [row.name for row in rows] == ["z-lib", "a-lib"]
    assert majority_version(["2", "1"]) == majority_version(["1", "2"]) == "1"
    assert majority_version([]) is None
