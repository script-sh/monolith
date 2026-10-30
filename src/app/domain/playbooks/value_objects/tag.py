"""Tags are labels the owner filters by, so two spellings of one label must be one tag.

Lowercased ASCII with hyphens, which is what keeps them stable in a URL query and comparable
by plain equality in SQL - a unicode tag would need a collation decision for every filter.
"""

import re
from typing import TYPE_CHECKING

from src.app.domain.playbooks.errors.playbook_errors import InvalidTagError, TooManyTagsError

if TYPE_CHECKING:
    from collections.abc import Iterable

MAX_TAGS_PER_PLAYBOOK = 10
MAX_TAG_LENGTH = 32

_TAG = re.compile(rf"[a-z0-9][a-z0-9-]{{0,{MAX_TAG_LENGTH - 1}}}")


def normalize_tags(raw: Iterable[str]) -> tuple[str, ...]:
    """Trimmed, lowercased, deduplicated and sorted. The limit counts distinct tags, so `Web`
    and `web` together are one tag and not two against it."""
    tags = sorted({item.strip().lower() for item in raw})
    for tag in tags:
        if not _TAG.fullmatch(tag):
            raise InvalidTagError(
                f"{tag!r} is not a tag: use up to {MAX_TAG_LENGTH} lowercase letters, digits "
                "and hyphens, starting with a letter or digit."
            )
    if len(tags) > MAX_TAGS_PER_PLAYBOOK:
        raise TooManyTagsError(MAX_TAGS_PER_PLAYBOOK)
    return tuple(tags)
