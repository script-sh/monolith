"""String rules every payload field shares, so a new module cannot inherit half of them."""

import re

_LONE_SURROGATE = re.compile(r"[\ud800-\udfff]")
# C0 and C1 minus nothing: fields that need exceptions state them, rather than each field
# reimplementing the set and getting a different answer.
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")

_PATH_MAX_LENGTH = 4096


def reject_unencodable(value: str, *, what: str) -> str:
    """A lone surrogate raises UnicodeEncodeError at hash time and NUL is refused by both
    jsonb and PostgreSQL text - so both would turn a bad request into a 500 if they survived
    this far. The hasher is required to be incapable of raising on validated input."""
    if "\x00" in value:
        raise ValueError(f"{what} may not contain a NUL character.")
    if _LONE_SURROGATE.search(value):
        raise ValueError(f"{what} may not contain an unpaired surrogate.")
    return value


def reject_control_characters(value: str, *, what: str, allowed: str = "") -> str:
    for character in _CONTROL.findall(value):
        if character not in allowed:
            raise ValueError(f"{what} may not contain control character {character!r}.")
    return value


def clean_text(value: str, *, what: str) -> str:
    return reject_control_characters(reject_unencodable(value, what=what), what=what)


def absolute_path(value: str, *, what: str) -> str:
    """Rejects rather than normalises, so a path has exactly one spelling and therefore one
    hash - and so the client is told, instead of silently receiving back a step it did not
    write. Length is measured as submitted; the binding limit is the byte size of the
    canonical form, which is checked once the whole payload is canonicalised."""
    clean_text(value, what=what)
    if not value.startswith("/"):
        raise ValueError(f"{what} must be an absolute path.")
    if len(value) > _PATH_MAX_LENGTH:
        raise ValueError(f"{what} may not exceed {_PATH_MAX_LENGTH} characters.")
    if value != "/":
        if value.endswith("/"):
            raise ValueError(f"{what} may not end with a slash.")
        segments = value.split("/")[1:]
        if any(segment == "" for segment in segments):
            raise ValueError(f"{what} may not contain an empty segment.")
        if any(segment in {".", ".."} for segment in segments):
            raise ValueError(f"{what} may not contain a '.' or '..' segment.")
    return value
