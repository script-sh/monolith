"""Every new module, on every target, through the real gate - bashlex and shellcheck.

The compiler is the author of these bodies, so a finding in one is ours and would refuse every
playbook that uses the module. Author text is deliberately hostile: `$`, both quotes, a backtick
and a backslash are what an escaping mistake or a SC2016 would surface on.
"""

from __future__ import annotations

import uuid

import pytest
from pydantic import TypeAdapter

from src.app.application.playbooks.services.gate import PublishGate
from src.app.domain.playbooks.value_objects.identifiers import VersionId
from src.app.domain.playbooks.value_objects.os_target import OsTarget, Targets
from src.app.domain.playbooks.value_objects.version_step import VersionStep
from src.app.domain.steps.payloads.context import StepContext
from src.app.domain.steps.payloads.modules import StepPayload
from src.app.domain.steps.value_objects.step_hash import StepHash
from src.app.infrastructure.validation.shellcheck_adapter import ShellcheckAdapter

pytestmark = pytest.mark.integration

HOSTILE = 'export PATH=$PATH:/opt/bin  # "it\'s" `here` \\ ${HOME}'

PAYLOADS: dict[str, dict[str, object]] = {
    "file": {"module": "file", "path": "/etc/app.conf", "content": f"{HOSTILE}\nsecond\n"},
    "file_absent": {"module": "file", "path": "/etc/app.conf", "state": "absent"},
    "file_owned": {"module": "file", "path": "/etc/x", "content": "x", "owner": "www-data"},
    "line": {"module": "line_in_file", "path": "/etc/profile", "line": HOSTILE},
    "line_absent": {
        "module": "line_in_file",
        "path": "/etc/profile",
        "line": HOSTILE,
        "state": "absent",
    },
    "service": {"module": "service", "name": "nginx", "state": "started", "enabled": True},
    "package_latest": {"module": "package", "name": "curl", "state": "latest"},
    "package_purged": {"module": "package", "name": "curl", "state": "purged"},
    "package_pinned": {"module": "package", "name": "curl", "version": "8.5.0-2ubuntu10.6"},
    "service_restarted": {"module": "service", "name": "nginx", "state": "restarted"},
    "service_reloaded": {"module": "service", "name": "nginx", "state": "reloaded"},
    "service_off": {"module": "service", "name": "cron", "state": "stopped", "enabled": False},
    "user": {
        "module": "user",
        "name": "deploy",
        "shell": "/bin/bash",
        "home": "/srv/deploy",
        "groups": ["adm", "wheel"],
    },
    "user_system": {"module": "user", "name": "svc", "system": True},
    "user_absent": {"module": "user", "name": "old", "state": "absent"},
    "download": {
        "module": "download",
        "url": "https://example.com/a.tgz?v=1&x=2",
        "path": "/opt/a.tgz",
        "sha256": "a" * 64,
        "owner": "root",
    },
    "sysctl": {"module": "sysctl", "key": "net.ipv4.ip_forward", "value": "1"},
    "group": {"module": "group", "name": "ops", "system": True},
    "group_absent": {"module": "group", "name": "old", "state": "absent"},
    "assert": {
        "module": "assert",
        "arch": ["x86_64", "aarch64"],
        "commands": ["curl", "tar"],
        "min_free_mb": 512,
        "path": "/var",
        "min_memory_mb": 256,
    },
    "cron": {
        "module": "cron",
        "name": "backup",
        "schedule": "15 3 * * 1-5",
        "command": f"tar czf /backup/$(date +%F).tgz /srv {HOSTILE}",
        "user": "deploy",
    },
    "cron_absent": {
        "module": "cron",
        "name": "backup",
        "schedule": "@daily",
        "command": "true",
        "state": "absent",
    },
    "template": {
        "module": "template",
        "path": "/etc/app.env",
        "content": f"DB=${{DB_PASSWORD}}\n{HOSTILE}\n",
        "owner": "app",
    },
}

_PAYLOAD = TypeAdapter[StepPayload](StepPayload)
ONE_TARGET_PER_FAMILY = list({target.family: target for target in OsTarget}.values())


@pytest.mark.parametrize("os_target", ONE_TARGET_PER_FAMILY)
@pytest.mark.parametrize("name", list(PAYLOADS))
async def test_the_compiled_body_passes_the_gate(name: str, os_target: OsTarget) -> None:
    payload = _PAYLOAD.validate_python(PAYLOADS[name])
    script, _ = await PublishGate(ShellcheckAdapter()).compile_and_check(
        version_id=VersionId(uuid.UUID("11111111-2222-3333-4444-555555555555")),
        version_number=1,
        targets=Targets.of([os_target]),
        version_context=StepContext(),
        steps=[
            (
                VersionStep(index=0, step_hash=StepHash("0" * 64), context=StepContext()),
                payload,
            )
        ],
    )

    assert script.startswith("#!/usr/bin/env bash")
