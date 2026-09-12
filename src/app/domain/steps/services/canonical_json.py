"""The canonical form of a payload, and the hash taken over it.

The hash IS the identity of a step, so everything here is load-bearing: a change to any rule
below silently produces different hashes for payloads that were previously identical, which
fragments deduplication permanently once rows exist. Golden hashes in the tests are the
tripwire.

Two stages are kept apart on purpose. Field validation (Pydantic) may rewrite, but only the
one field it is declared on. Canonicalisation rewrites uniformly - NFC, key order, separators
- and is what every future module inherits for free. Anything field-specific must stay out of
here; conversely NFC must stay in here, because forgetting it on one field of one future
module would fragment dedup with no error anywhere.
"""

import json
import unicodedata
from collections.abc import Mapping, Sequence
from hashlib import sha256

from src.app.domain.steps.errors.step_errors import AmbiguousPayloadKeysError
from src.app.domain.steps.value_objects.step_hash import StepHash

type JsonScalar = str | int | bool | None
type JsonValue = JsonScalar | Sequence["JsonValue"] | Mapping[str, "JsonValue"]


def canonicalize(value: JsonValue) -> JsonValue:
    """NFC-normalise every string including keys, sort every mapping by code point, and drop
    every None-valued MAPPING entry. Returns a new structure; the argument is not mutated.

    Note the asymmetry: None is dropped from mappings and KEPT inside sequences, because a
    null at index 3 of an array is positional and removing it would renumber its neighbours.
    No schema shipped today has a nullable array element, so the sequence case is unreachable
    - the first module that adds one must decide deliberately which reading it wants and
    record it here, because the two hash differently.

    Sorting is by Unicode code point, not by locale collation and not by jsonb's internal
    length-then-value order. Code-point order and UTF-8 byte order coincide, so either
    statement of the rule gives the same answer, but the implementation is code-point order
    and a test pins a non-ASCII case so the distinction is not merely asserted.
    """
    if isinstance(value, str):
        return unicodedata.normalize("NFC", value)
    # Before Sequence: bool is an int, and str is a Sequence.
    if value is None or isinstance(value, bool | int):
        return value
    if isinstance(value, Mapping):
        canonical: dict[str, JsonValue] = {}
        for raw_key, raw_value in value.items():
            if raw_value is None:
                continue
            key = unicodedata.normalize("NFC", raw_key)
            # Raising beats letting one entry silently overwrite the other, which would be a
            # hash computed over data the caller did not send.
            if key in canonical:
                raise AmbiguousPayloadKeysError
            canonical[key] = canonicalize(raw_value)
        return {key: canonical[key] for key in sorted(canonical)}
    if isinstance(value, Sequence):
        return [canonicalize(item) for item in value]
    raise TypeError(f"{type(value).__name__} is not a JSON value.")


def canonical_json_bytes(value: JsonValue) -> bytes:
    """The exact bytes that get hashed, and the exact value that gets stored.

    For anything that passed payload validation this cannot raise UnicodeEncodeError and
    cannot raise ValueError out of json.dumps - NUL and lone surrogates are refused at
    validation, and no payload field is typed float, so allow_nan has nothing to fire on.
    Those are the two failures that would turn a bad request into a 500. It can still raise
    AmbiguousPayloadKeysError, which is a precondition violation rather than an encoding one.

    sort_keys is redundant after canonicalize() and kept as a second guarantee costing
    nothing. ensure_ascii=False means the bytes are UTF-8 rather than \\uXXXX escapes;
    flipping it would give every non-ASCII payload a stable but different hash, which is a
    silent and total dedup break.
    """
    return json.dumps(
        canonicalize(value),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def digest(value: JsonValue) -> StepHash:
    return StepHash(sha256(canonical_json_bytes(value)).hexdigest())
