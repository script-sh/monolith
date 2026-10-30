"""What a script expects the target to provide. Each case is a way the list could lie: naming a
variable the run never needs (noise the owner learns to ignore) or missing one it does (the run
stops on their server)."""

from __future__ import annotations

import pytest

from src.app.domain.compiler.variables import required_variables


def needs(script: str, env: dict[str, str] | None = None) -> list[str]:
    return required_variables([env or {}], [script])


def test_a_placeholder_in_an_env_value_is_required_even_inside_a_longer_value() -> None:
    assert required_variables([{"DB_URL": "postgres://app:${DB_PASSWORD}@db/app"}], []) == [
        "DB_PASSWORD"
    ]


@pytest.mark.parametrize(
    "read", ['echo "$API_TOKEN"', "echo ${API_TOKEN}", "x=${API_TOKEN:?unset}"]
)
def test_a_variable_a_script_reads_is_required(read: str) -> None:
    assert needs(read) == ["API_TOKEN"]


@pytest.mark.parametrize(
    "script",
    [
        "echo ${REGION:-eu}",
        "echo ${REGION-eu} ${REGION:=eu} ${REGION:+set}",
        "REGION=eu\necho $REGION",
        "export REGION=eu; echo $REGION",
        "for REGION in a b; do echo $REGION; done",
        "read -r REGION\necho $REGION",
        "echo $HOME $PATH $USER",
        "echo $region",
        "# echo $REGION",
        "echo '$REGION'",
        "cat <<'EOF'\n$REGION\nEOF",
    ],
    ids=[
        "default",
        "other-defaults",
        "assigned",
        "exported",
        "loop",
        "read",
        "system",
        "lowercase",
        "comment",
        "single-quoted",
        "quoted-heredoc",
    ],
)
def test_nothing_the_run_never_needs_is_listed(script: str) -> None:
    assert needs(script) == []


def test_a_variable_the_context_exports_is_provided_not_required() -> None:
    assert needs('echo "$APP_ENV"', {"APP_ENV": "prod"}) == []


def test_an_unquoted_heredoc_body_is_expanded_and_so_is_read() -> None:
    assert needs("cat <<EOF\n$API_TOKEN\nEOF") == ["API_TOKEN"]
