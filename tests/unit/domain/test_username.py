from __future__ import annotations

import pytest

from src.app.domain.users.errors.user_errors import InvalidUsernameError
from src.app.domain.users.value_objects.username import (
    MAX_USERNAME_LENGTH,
    RESERVED_USERNAMES,
    Username,
)


@pytest.mark.parametrize("raw", ["marat", "a-b", "a_b", "user1", "x9z", "a" * MAX_USERNAME_LENGTH])
def test_a_usable_handle_is_accepted(raw: str) -> None:
    assert Username(raw).value == raw


@pytest.mark.parametrize(
    ("raw", "why"),
    [
        ("ab", "too short"),
        ("a" * (MAX_USERNAME_LENGTH + 1), "too long"),
        ("", "empty"),
        ("   ", "whitespace only"),
        ("-ab", "leading separator"),
        ("ab-", "trailing separator"),
        ("_ab", "leading underscore"),
        ("a--b", "doubled separator"),
        ("a__b", "doubled underscore"),
        ("a-_b", "mixed doubled separator"),
        ("12345", "all digits, mistakable for an id"),
        ("has space", "space"),
        ("has.dot", "dot"),
        ("has/slash", "slash"),
        ("héllo", "non-ascii"),
    ],
)
def test_an_unusable_handle_is_rejected(raw: str, why: str) -> None:
    with pytest.raises(InvalidUsernameError):
        Username(raw)


@pytest.mark.parametrize("reserved", ["admin", "api", "pull", "health", "docs", "ghost", "shell"])
def test_a_reserved_handle_is_well_formed_and_merely_unavailable(reserved: str) -> None:
    """Constructing it must succeed. Every read from the users table builds a Username, so a
    shape rule here would make an existing holder's row unreadable the day its name joins the
    list - and the list grows with every new top-level route. Availability is UsernamePolicy's
    job; this only asserts the value object stays out of it.

    Short entries like `me` and `u` are deliberately absent: they are reserved as route names
    but too short to be handles at all, so the shape rule refuses them first."""
    assert Username(reserved).is_reserved


def test_case_and_surrounding_whitespace_are_normalised() -> None:
    assert Username("  MaRaT  ").value == "marat"


def mounted_paths() -> list[str]:
    """Read from the OpenAPI schema rather than router.routes, which this FastAPI version
    exposes as opaque wrappers with no path on them."""
    from src.app.bootstrap import create_app

    return sorted(create_app().openapi()["paths"])


def test_every_sibling_of_the_username_slot_is_reserved() -> None:
    """The one place a handle can genuinely collide: a literal route directly beside
    /users/{username}. Fails when such a route is added without reserving its name, rather
    than later when somebody's profile stops resolving."""
    prefix = "/api/v1/users/"
    siblings = {
        path[len(prefix) :].split("/")[0]
        for path in mounted_paths()
        if path.startswith(prefix) and "{" not in path[len(prefix) :].split("/")[0]
    }

    assert siblings, "no sibling routes were found, so this test proves nothing"
    assert siblings <= RESERVED_USERNAMES, siblings - RESERVED_USERNAMES


def test_every_root_segment_is_reserved() -> None:
    """Cheap insurance: it keeps a bare-root /<username> form available as a later choice
    instead of something a live handle would already have broken."""
    roots = {path.strip("/").split("/")[0] for path in mounted_paths()}

    assert roots <= RESERVED_USERNAMES, roots - RESERVED_USERNAMES


class TestConfusables:
    @pytest.mark.parametrize(
        ("left", "right"),
        [
            ("paypa1", "paypal"),
            ("g00gle", "google"),
            ("m1crosoft", "mlcrosoft"),
            ("5cript", "script"),
        ],
    )
    def test_look_alike_handles_share_a_skeleton(self, left: str, right: str) -> None:
        assert Username(left).skeleton == Username(right).skeleton

    @pytest.mark.parametrize(("left", "right"), [("marat", "sergei"), ("alpha", "alpine")])
    def test_distinct_handles_do_not(self, left: str, right: str) -> None:
        assert Username(left).skeleton != Username(right).skeleton

    def test_a_skeleton_is_stable(self) -> None:
        assert Username("marat").skeleton == Username("marat").skeleton
