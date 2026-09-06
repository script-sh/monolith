"""A guard on the test suite itself."""

from __future__ import annotations

from collections import Counter
from pathlib import Path

TESTS_ROOT = Path(__file__).resolve().parents[1]


def test_test_module_basenames_are_unique() -> None:
    """The test directories are not packages, so two files sharing a name make pytest fail
    *collection* - the whole run, not one test. It passes in isolation, which is what makes
    it confusing, so it is worth catching here."""
    names = Counter(path.name for path in TESTS_ROOT.rglob("test_*.py"))
    duplicates = {name: count for name, count in names.items() if count > 1}

    assert not duplicates, f"rename one of each: {duplicates}"
