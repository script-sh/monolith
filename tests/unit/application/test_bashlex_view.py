"""The copy of a script bashlex is shown. It must parse wherever bash would, and it must not turn a
script bash would reject into one that parses."""

from __future__ import annotations

import bashlex
import pytest

from src.app.application.playbooks.services.gate import bashlex_view


@pytest.mark.parametrize(
    "script",
    [
        "cat > /etc/x <<'EOF'\n$HOME $( unbalanced `\nEOF\necho done\n",
        'cat <<-"END" > /a\n\tbody\n\tEND\n',
        "x=$(cat <<'A'\nhi\nA\n)\necho \"$x\"\n",
        "a <<'X' && b <<'Y'\none\nX\ntwo\nY\n",
        "cat <<\\EOF\n$literal\nEOF\n",
    ],
    ids=[
        "quoted",
        "dash-double-quoted",
        "in-substitution",
        "two-on-a-line",
        "backslash",
    ],
)
def test_a_heredoc_parses_inside_the_subshell_every_step_is_compiled_into(script: str) -> None:
    """Inside `( … )` bashlex refuses every heredoc, quoted or not - and that is where every
    `raw_shell` body ends up. Top-level cases alone missed it."""
    step = f"(\n{script}) </dev/null\n"
    with pytest.raises(bashlex.errors.ParsingError):
        bashlex.parse(step)

    bashlex.parse(bashlex_view(step))


def test_a_script_broken_outside_its_heredoc_is_still_broken() -> None:
    with pytest.raises(bashlex.errors.ParsingError):
        bashlex.parse(bashlex_view("cat <<'EOF'\nfine\nEOF\nif true; then\n  echo open\n"))


def test_a_here_string_is_left_alone() -> None:
    assert bashlex_view('grep x <<< "$y"') == 'grep x <<< "$y"'
