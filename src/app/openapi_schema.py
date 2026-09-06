"""Writes the OpenAPI schema to a file so it can be committed and diffed.

The schema is the contract the web client generates its types from, and CI fails when
the committed copy drifts from the code, which is the only thing that makes it
trustworthy. Built from create_app directly because /openapi.json is off by default.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from src.app.bootstrap import create_app

SCHEMA_PATH = Path("docs/openapi.json")


def render() -> str:
    return json.dumps(create_app().openapi(), indent=2, sort_keys=True) + "\n"


def main() -> int:
    check_only = "--check" in sys.argv
    rendered = render()
    if check_only:
        current = SCHEMA_PATH.read_text() if SCHEMA_PATH.exists() else ""
        if current != rendered:
            sys.stderr.write(
                f"{SCHEMA_PATH} is out of date. Run `make openapi` and commit the result.\n"
            )
            return 1
        return 0
    SCHEMA_PATH.write_text(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
