import pytest

from src.app.assistant.destinations import RefusedError, navigation

PLAYBOOK = "0b6f2b8e-4a35-4a8e-9a4f-3f1f3d0c2a11"


def test_focus_fills_the_tab_it_lives_on() -> None:
    body = navigation("workspace_settings", {}, "Policy", [], "network_rules")

    assert body["params"] == {"tab": "policy"}
    assert body["focus"] == "network_rules"


def test_focus_on_another_tab_than_the_one_asked_for_is_refused() -> None:
    with pytest.raises(RefusedError):
        navigation(
            "playbook",
            {"playbook_id": PLAYBOOK, "tab": "settings"},
            "Run",
            [PLAYBOOK],
            "run_command",
        )


def test_focus_on_a_tabless_page_leaves_the_params_alone() -> None:
    body = navigation("account_settings", None, "Settings", [], "sign_in_methods")

    assert body["params"] == {}


def test_the_steps_of_a_playbook_open_its_steps_tab_not_the_overview() -> None:
    body = navigation("playbook", {"playbook_id": PLAYBOOK}, "Steps", [PLAYBOOK], "steps")

    assert body["params"] == {"playbook_id": PLAYBOOK, "tab": "steps"}


@pytest.mark.parametrize(
    ("destination", "focus"),
    [("fleet", "members"), ("account_settings", "members"), ("account_settings", 3)],
)
def test_a_focus_the_page_does_not_have_is_refused(destination: str, focus: object) -> None:
    with pytest.raises(RefusedError):
        navigation(destination, {}, "Go", [], focus)


def test_no_focus_keeps_the_body_without_one() -> None:
    assert "focus" not in navigation("account_settings", None, "Settings", [])
