"""The step vocabulary, described for whoever authors steps - a person reading the API, an editor
building its menus, or a generator building its output schema (`GROUNDWORK_SPEC.md` C).

One table, in the order a menu should offer it. A test asserts it names every `ModuleName`
exactly once and that every example validates, so a module cannot ship undescribed and an example
cannot rot.
"""

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from src.app.domain.steps.payloads.modules import (
    AssertPayload,
    CommandPayload,
    CronPayload,
    DirectoryPayload,
    DownloadPayload,
    FilePayload,
    GroupPayload,
    LineInFilePayload,
    PackagePayload,
    RawShellPayload,
    ServicePayload,
    SysctlPayload,
    TemplatePayload,
    UserPayload,
)
from src.app.domain.steps.value_objects.module_name import ModuleName

if TYPE_CHECKING:
    from pydantic import BaseModel


@dataclass(frozen=True, slots=True)
class ModuleInfo:
    name: ModuleName
    model: type[BaseModel]
    summary: str
    example: dict[str, Any]


CATALOG: Final[tuple[ModuleInfo, ...]] = (
    ModuleInfo(
        ModuleName.ASSERT,
        AssertPayload,
        "Stop the run early, with a named reason, unless the machine has the expected "
        "architecture, commands, free disk space or memory. Put it first.",
        {"module": "assert", "arch": ["x86_64"], "min_free_mb": 1024},
    ),
    ModuleInfo(
        ModuleName.PACKAGE,
        PackagePayload,
        "Install, upgrade (`latest`), pin to a `version`, remove or purge a package with "
        "the target's package manager (apt or apk).",
        {"module": "package", "name": "nginx", "state": "present"},
    ),
    ModuleInfo(
        ModuleName.DIRECTORY,
        DirectoryPayload,
        "Ensure a directory exists with a mode and owner, or is removed when empty.",
        {"module": "directory", "path": "/srv/app", "mode": "0750", "owner": "deploy"},
    ),
    ModuleInfo(
        ModuleName.FILE,
        FilePayload,
        "Write a file with exact content, mode and owner. Content is literal: ${NAME} is not "
        "expanded.",
        {"module": "file", "path": "/etc/app/app.ini", "content": "port = 8080\n"},
    ),
    ModuleInfo(
        ModuleName.TEMPLATE,
        TemplatePayload,
        "Write a file like `file`, but expand every ${NAME} on the target from its environment. "
        "Nothing else expands; an unset ${NAME} stops the run.",
        {"module": "template", "path": "/etc/app/.env", "content": "DB_PASSWORD=${DB_PASSWORD}\n"},
    ),
    ModuleInfo(
        ModuleName.LINE_IN_FILE,
        LineInFilePayload,
        "Ensure one exact line is present in, or absent from, a file.",
        {"module": "line_in_file", "path": "/etc/ssh/sshd_config", "line": "PermitRootLogin no"},
    ),
    ModuleInfo(
        ModuleName.SERVICE,
        ServicePayload,
        "Start, stop, restart or reload a service and enable or disable it at boot (systemd, or "
        "OpenRC on Alpine). A restart or reload always runs and is never part of a drift check.",
        {"module": "service", "name": "nginx", "state": "started", "enabled": True},
    ),
    ModuleInfo(
        ModuleName.USER,
        UserPayload,
        "Ensure a user account exists and belongs to groups; absent removes it but keeps its home.",
        {"module": "user", "name": "deploy", "shell": "/bin/bash", "groups": ["docker"]},
    ),
    ModuleInfo(
        ModuleName.GROUP,
        GroupPayload,
        "Ensure a group exists or is removed.",
        {"module": "group", "name": "deploy"},
    ),
    ModuleInfo(
        ModuleName.CRON,
        CronPayload,
        "Schedule a command with cron. On Ubuntu/Debian install the `cron` package first; Alpine "
        "has crond built in. `%` is escaped for you.",
        {
            "module": "cron",
            "name": "backup",
            "schedule": "@daily",
            "command": "/usr/local/bin/backup",
        },
    ),
    ModuleInfo(
        ModuleName.DOWNLOAD,
        DownloadPayload,
        "Fetch a file over https, verified against its sha256 before it is put in place.",
        {
            "module": "download",
            "url": "https://example.com/app.tar.gz",
            "path": "/opt/app.tar.gz",
            "sha256": "0" * 64,
        },
    ),
    ModuleInfo(
        ModuleName.SYSCTL,
        SysctlPayload,
        "Set a kernel parameter now and persist it in /etc/sysctl.d.",
        {"module": "sysctl", "key": "net.ipv4.ip_forward", "value": "1"},
    ),
    ModuleInfo(
        ModuleName.COMMAND,
        CommandPayload,
        "Run one allow-listed program (systemctl, service, sysctl, ss, hostname, ldconfig, "
        "update-ca-certificates) with literal arguments.",
        {"module": "command", "argv": ["systemctl", "reload", "nginx"]},
    ),
    ModuleInfo(
        ModuleName.RAW_SHELL,
        RawShellPayload,
        "A bash snippet, checked by shellcheck. The escape hatch: prefer a typed module when one "
        "fits, because only typed steps are idempotent by construction.",
        {"module": "raw_shell", "script": "systemctl daemon-reload\n"},
    ),
)
