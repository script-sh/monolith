import hashlib
import uuid
from datetime import UTC, datetime

import pytest

from src.app.application.common.ports.script_signer import PublicKey, ScriptSigner
from src.app.application.machine_jobs.machine_tasks import canonical_params
from src.app.application.machine_jobs.signing import sign_job
from src.app.domain.machine_jobs.errors import InvalidJobParamsError
from src.app.domain.machine_jobs.job import JobKind
from src.app.domain.signing.comments import JOB_COMMENT_PATTERN, JOB_COMMENT_PATTERN_2

EXPIRES = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)


class Recording(ScriptSigner):
    def __init__(self) -> None:
        self.comments: list[str] = []

    def public_key(self) -> PublicKey | None:
        return PublicKey(key_id="0123456789ABCDEF", public_key="RWQ")

    def sign(self, script: bytes, comment: str) -> str | None:
        assert script == comment.encode()
        self.comments.append(comment)
        return "signed"


def signed(kind: JobKind, version: uuid.UUID | None, params: str) -> str:
    signer = Recording()
    sign_job(
        signer,
        job_id=uuid.uuid4(),
        machine_id=uuid.uuid4(),
        kind=kind,
        version_id=version,
        expires_at=EXPIRES,
        params=params,
    )
    return signer.comments[0]


def test_a_job_without_a_version_is_signed_as_v2_over_the_hash_of_its_exact_params() -> None:
    params = canonical_params(JobKind.INSPECT, {"limit": 5, "inspection": "top_processes"})

    comment = signed(JobKind.INSPECT, None, params)
    matched = JOB_COMMENT_PATTERN_2.match(comment)

    assert params == '{"inspection":"top_processes","limit":5}'
    assert matched is not None
    assert matched.group(4) == hashlib.sha256(params.encode()).hexdigest()
    assert JOB_COMMENT_PATTERN.match(comment) is None


def test_apply_and_check_keep_the_v1_line_and_v1_never_matches_the_versionless_pattern() -> None:
    comment = signed(JobKind.CHECK, uuid.uuid4(), "{}")

    assert JOB_COMMENT_PATTERN.match(comment) is not None
    assert JOB_COMMENT_PATTERN_2.match(comment) is None
    assert "params_sha256" not in comment


def test_changing_one_byte_of_the_params_changes_the_signed_line() -> None:
    first = canonical_params(JobKind.INSPECT, {"inspection": "service_log", "unit": "nginx"})
    second = canonical_params(JobKind.INSPECT, {"inspection": "service_log", "unit": "nginx2"})

    assert (
        signed(JobKind.INSPECT, None, first).split(" params_sha256=")[1][:64]
        != (signed(JobKind.INSPECT, None, second).split(" params_sha256=")[1][:64])
    )


@pytest.mark.parametrize(
    ("kind", "params"),
    [
        (JobKind.REBOOT, {"force": True}),
        (JobKind.INSPECT, {}),
        (JobKind.INSPECT, {"inspection": "top; reboot"}),
        (JobKind.INSPECT, {"inspection": "Top"}),
        (JobKind.INSPECT, {"inspection": "service_log", "unit": "x" * 5000}),
        (JobKind.APPLY, {}),
    ],
)
def test_params_the_agent_would_have_to_trust_are_refused_before_anything_is_signed(
    kind: JobKind, params: dict[str, object]
) -> None:
    with pytest.raises(InvalidJobParamsError):
        canonical_params(kind, params)
