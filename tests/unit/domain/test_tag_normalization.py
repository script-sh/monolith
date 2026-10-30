"""Two spellings of one label must be one tag, or a filter chip silently misses half of them."""

from __future__ import annotations

import pytest

from src.app.domain.playbooks.errors.playbook_errors import InvalidTagError, TooManyTagsError
from src.app.domain.playbooks.value_objects.tag import MAX_TAGS_PER_PLAYBOOK, normalize_tags


def test_spellings_of_one_tag_collapse_and_the_set_comes_back_sorted() -> None:
    assert normalize_tags([" Web ", "web", "DB", "ci-cd"]) == ("ci-cd", "db", "web")


def test_the_limit_counts_distinct_tags_not_the_raw_list() -> None:
    """Eleven entries that are ten tags is ten tags. Counting before deduplication would refuse
    a client that merely repeated itself."""
    raw = [f"t{index}" for index in range(MAX_TAGS_PER_PLAYBOOK)] + ["T0"]

    assert len(normalize_tags(raw)) == MAX_TAGS_PER_PLAYBOOK
    with pytest.raises(TooManyTagsError):
        normalize_tags([*raw, "one-more"])


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        "-leading-hyphen",
        "under_score",
        "with space",
        "ünïcode",
        "a" * 33,
        # Matched against the whole string: a search would accept this for its first line.
        "web\nrm",
    ],
)
def test_a_value_no_filter_could_be_typed_for_is_refused(raw: str) -> None:
    with pytest.raises(InvalidTagError):
        normalize_tags([raw])


def test_the_longest_allowed_tag_is_accepted() -> None:
    assert normalize_tags(["a" * 32]) == ("a" * 32,)
