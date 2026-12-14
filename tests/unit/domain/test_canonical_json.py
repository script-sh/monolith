"""The hash is the identity of a step, so every test here is aimed at a way this code could
be silently wrong - producing a different hash with no error anywhere, which fragments
deduplication permanently once rows exist."""

from __future__ import annotations

from typing import Any, Literal, get_args, get_origin

import pytest
from pydantic import BaseModel, TypeAdapter, ValidationError

from src.app.domain.steps.errors.step_errors import AmbiguousPayloadKeysError
from src.app.domain.steps.payloads.context import StepContext
from src.app.domain.steps.payloads.modules import (
    CommandPayload,
    DirectoryPayload,
    PackagePayload,
    RawShellPayload,
    StepPayload,
)
from src.app.domain.steps.services.canonical_json import canonical_json_bytes, canonicalize
from src.app.domain.steps.services.step_factory import canonical_step

_PAYLOAD_MODELS: list[type[BaseModel]] = [
    PackagePayload,
    DirectoryPayload,
    CommandPayload,
    RawShellPayload,
]
# Context is not hashed, but the same two rules protect the unchanged-version comparison.
_HASHED_LIKE_MODELS: list[type[BaseModel]] = [*_PAYLOAD_MODELS, StepContext]


def _hash_of(payload: dict[str, Any]) -> str:
    return canonical_step(TypeAdapter(StepPayload).validate_python(payload)).hash_id.value


def test_the_same_text_in_two_unicode_forms_is_one_step() -> None:
    """A script pasted from macOS is NFD and the same script from Linux is NFC: different
    bytes, one meaning. Without NFC in the canonicaliser they would be two CAS rows."""
    decomposed = "echo 'café'\n"
    precomposed = "echo 'café'\n"
    assert decomposed != precomposed

    from_nfd = canonical_step(RawShellPayload(module="raw_shell", script=decomposed))
    from_nfc = canonical_step(RawShellPayload(module="raw_shell", script=precomposed))

    assert from_nfd.hash_id == from_nfc.hash_id
    # And the stored form is the precomposed one, not whichever arrived first.
    assert from_nfd.document["script"] == precomposed


def test_key_order_inside_a_nested_object_does_not_change_the_hash() -> None:
    """A top-level-only sort passes every flat payload and fails the first nested one - and
    no future module is flat."""
    one = canonical_json_bytes({"outer": {"b": 1, "a": {"z": True, "y": False}}})
    other = canonical_json_bytes({"outer": {"a": {"y": False, "z": True}, "b": 1}})

    assert one == other


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        (
            {"module": "package", "name": "nginx"},
            "343178d7ca173250d9cb66ccd7661fbfe3661b147b7be20fe9972962c5c50ee8",
        ),
        (
            {"module": "directory", "path": "/etc/app"},
            "a560eefb089353fa6959f20711581dac88f5ae08e3d96ec91a6386c3fc666bfb",
        ),
        (
            {"module": "command", "argv": ["systemctl", "restart", "nginx"]},
            "8b11ba82bda85479c6224cf652b0fd7ea8deb65b7d25fd29451ca89561e40d02",
        ),
        (
            {"module": "raw_shell", "script": "echo hi\n"},
            "676b7cf3c8584d1d4aa127a104394ea2191cf22f90f91c7d5631729151cff4e9",
        ),
    ],
)
def test_golden_hashes(payload: dict[str, Any], expected: str) -> None:
    """The tripwire for every accidental change to the algorithm OR to a default.

    These four were derived by hand - the canonical byte string written out from the rules,
    then hashed with coreutils sha256sum - deliberately without running this implementation.
    A golden hash produced by pasting the code's own output would certify whatever the code
    happened to do, bug included. Re-derive them the same way if they ever need to change,
    and expect changing them to be a decision rather than a fix.
    """
    assert _hash_of(payload) == expected


def test_an_absent_optional_field_and_an_explicit_null_are_one_step() -> None:
    assert _hash_of({"module": "directory", "path": "/x", "owner": None}) == _hash_of(
        {"module": "directory", "path": "/x"}
    )


def test_no_optional_field_defaults_to_an_empty_container() -> None:
    """None is dropped from the canonical mapping while [] and {} are kept, so a field
    defaulting to an empty container would give absence and emptiness two hashes."""
    for model in _HASHED_LIKE_MODELS:
        for name, field in model.model_fields.items():
            assert field.default not in ([], {}), f"{model.__name__}.{name}"


def test_no_payload_field_is_a_float() -> None:
    """JSON has one number type: a float field receiving 2 serialises as 2.0 while an int
    field serialises as 2, which is two hashes for one value."""

    def leaves(annotation: Any) -> list[Any]:
        arguments = get_args(annotation)
        if get_origin(annotation) is Literal:
            return []
        return [leaf for argument in arguments for leaf in leaves(argument)] or [annotation]

    for model in _HASHED_LIKE_MODELS:
        for name, field in model.model_fields.items():
            assert float not in leaves(field.annotation), f"{model.__name__}.{name}"


@pytest.mark.parametrize("hostile", ["nul\x00here", "surrogate\ud800here"])
def test_unencodable_characters_are_refused_at_validation(hostile: str) -> None:
    """Never a UnicodeEncodeError out of the hasher and never a jsonb error at insert: both
    would turn a bad request into a 500."""
    with pytest.raises(ValidationError):
        RawShellPayload(module="raw_shell", script=hostile)


def test_non_ascii_is_encoded_as_utf8_rather_than_escaped() -> None:
    """ensure_ascii=False is part of the identity. Flipping it would give every non-ASCII
    payload a stable but different hash - a silent, total dedup break."""
    encoded = canonical_json_bytes({"module": "package", "name": "набор"})

    assert "набор".encode() in encoded
    # No \uXXXX escape of any kind: the bytes are UTF-8, not an escaped ASCII form.
    assert bytes([0x5C, 0x75]) not in encoded


def test_an_unknown_key_is_refused_rather_than_dropped() -> None:
    """Dropping it would hash the rest and hand the caller back a step they did not write."""
    with pytest.raises(ValidationError):
        PackagePayload(module="package", name="nginx", surprise="yes")  # type: ignore[call-arg]


def test_keys_colliding_after_normalisation_raise_rather_than_overwrite() -> None:
    """Unreachable through any shipped schema - every field name is ASCII - so it is asserted
    against the raw canonicaliser, which is what a future free-form map will use."""
    with pytest.raises(AmbiguousPayloadKeysError):
        canonicalize({"café": 1, "café": 2})


def test_non_ascii_keys_sort_by_code_point() -> None:
    """Not locale collation, and not jsonb's internal length-then-value order - jsonb would
    put the shorter key first regardless of content."""
    encoded = canonical_json_bytes({"я": 1, "ж": 2, "zz": 3}).decode()

    assert encoded.index('"zz"') < encoded.index('"ж"') < encoded.index('"я"')


def test_context_cannot_reach_the_hash() -> None:
    """CAS purity, asserted structurally: there is no parameter through which context could
    enter, and no payload variant declares a context field."""
    for model in _PAYLOAD_MODELS:
        assert "context" not in model.model_fields

    signature = canonical_step.__annotations__
    assert set(signature) == {"payload", "return"}


def test_env_key_order_does_not_change_the_canonical_context() -> None:
    """Context is never hashed, so this cannot affect a step - but the unchanged-version
    check compares canonical context, and key order must not make an unchanged save look
    changed."""
    one = StepContext(env={"B": "2", "A": "1"})
    other = StepContext(env={"A": "1", "B": "2"})

    assert canonical_json_bytes(one.model_dump(mode="json")) == canonical_json_bytes(
        other.model_dump(mode="json")
    )


def test_a_package_step_written_before_states_and_versions_existed_keeps_its_hash() -> None:
    import hashlib

    step = canonical_step(PackagePayload(module="package", name="nginx"))

    assert (
        step.hash_id.value
        == hashlib.sha256(b'{"module":"package","name":"nginx","state":"present"}').hexdigest()
    )
    assert "version" not in step.document


def test_a_version_pins_only_an_installed_package_and_is_part_of_the_hash() -> None:
    pinned = canonical_step(PackagePayload(module="package", name="nginx", version="1.22.1-9"))
    bare = canonical_step(PackagePayload(module="package", name="nginx"))

    assert pinned.hash_id != bare.hash_id
    for state in ("absent", "latest", "purged"):
        with pytest.raises(ValidationError):
            PackagePayload(module="package", name="nginx", state=state, version="1")
    with pytest.raises(ValidationError):
        PackagePayload(module="package", name="nginx", version="1; rm -rf /")
