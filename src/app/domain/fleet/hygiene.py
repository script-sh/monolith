"""Package hygiene (`MACHINE_INSIGHT_PLAN` 6.1): what a machine's inventory says could be tidier.

Pure: the same inventory, listening ports and managed packages always give the same findings.
A finding that removes something never touches the guard list, a package a playbook applied in
30 days manages, or a package that owns a running executable.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Final, Literal

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from src.app.domain.fleet.inventory import InventoryDocument, PackageDetail

UNUSED_AFTER: Final = timedelta(days=90)
OLD_IMAGE_AFTER: Final = timedelta(days=30)
LARGE_MB: Final = 100
DATABASE_PORTS: Final = frozenset({5432, 3306, 6379, 27017, 9200, 11211, 5672, 2379})
GUARDED_PRIORITIES: Final = frozenset({"required", "important"})
GUARDED_NAMES: Final = frozenset(
    {
        "scriptsh",
        "openssh-server",
        "openssh-client",
        "sudo",
        "udev",
        "apt",
        "dpkg",
        "apk-tools",
        "ca-certificates",
        "tzdata",
        "cloud-init",
        "ifupdown",
        "network-manager",
        "linux-firmware",
        "openrc",
        "busybox",
        "alpine-base",
        "alpine-baselayout",
    }
)
GUARDED_PREFIXES: Final = ("systemd", "netplan", "grub", "shim")
_PYTHON_RUNTIME: Final = re.compile(r"^python3\.\d+$")
_KERNEL_IMAGE: Final = "linux-image-"

Group = Literal["security", "updates", "cleanup", "maybe_unused", "exposure"]
Confidence = Literal["certain", "likely", "possible"]


class Rule(StrEnum):
    SECURITY_UPDATE = "security_update"
    FIXABLE_VULNERABILITY = "fixable_vulnerability"
    UPDATE = "update"
    AUTOREMOVE = "autoremove"
    RESIDUAL_CONFIG = "residual_config"
    OLD_KERNEL = "old_kernel"
    REBOOT_PENDING = "reboot_pending"
    IDLE_SERVICE = "idle_service"
    UNUSED_PROGRAM = "unused_program"
    OUTDATED_LIBRARY = "outdated_library"
    DUPLICATE_RUNTIME = "duplicate_runtime"
    LARGE_UNUSED = "large_unused"
    PUBLIC_DATABASE_PORT = "public_database_port"
    OLD_DOCKER_IMAGES = "old_docker_images"


@dataclass(frozen=True, slots=True)
class Listening:
    proto: str
    port: int
    public: bool
    process: str = ""


@dataclass(frozen=True, slots=True)
class HygieneInputs:
    document: InventoryDocument
    now: datetime
    listening: tuple[Listening, ...] = ()
    managed_packages: frozenset[str] = field(default_factory=frozenset)


@dataclass(frozen=True, slots=True)
class Recommendation:
    rule: Rule
    subject: str
    group: Group
    confidence: Confidence
    evidence: Mapping[str, object]
    step: Mapping[str, object] | None = None
    saves_mb: int | None = None

    @property
    def evidence_key(self) -> str:
        canonical = json.dumps(self.evidence, sort_keys=True, separators=(",", ":"), default=str)
        return hashlib.sha256(canonical.encode()).hexdigest()


def package_step(name: str, state: str) -> dict[str, object]:
    return {"module": "package", "name": name, "state": state}


def _version_key(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in re.findall(r"\d+", version))


def _mb(size_kb: int) -> int:
    return max(size_kb // 1024, 0)


def _is_guarded(name: str, detail: PackageDetail | None, inputs: HygieneInputs) -> bool:
    if name in GUARDED_NAMES or name.startswith(GUARDED_PREFIXES):
        return True
    if name in inputs.managed_packages:
        return True
    if detail is not None and (detail.essential or detail.priority in GUARDED_PRIORITIES):
        return True
    running = inputs.document.sections.kernels.running if inputs.document.sections.kernels else ""
    if running and name.startswith(("linux-image-", "linux-modules-", "linux-headers-")):
        return running in name
    last = inputs.document.sections.last_used
    return bool(last is not None and last.items.get(name) and last.items[name].running)


def _parsed(value: str) -> datetime | None:
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def recommend(inputs: HygieneInputs) -> list[Recommendation]:
    found: list[Recommendation] = []
    for rule in (
        _updates,
        _cleanup,
        _old_kernels,
        _reboot,
        _unused,
        _duplicate_runtimes,
        _database_ports,
        _old_images,
    ):
        found.extend(rule(inputs))
    return sorted(found, key=lambda item: (item.group, item.rule, item.subject))


def _updates(inputs: HygieneInputs) -> Iterable[Recommendation]:
    packages = inputs.document.sections.packages
    if packages is None:
        return
    for upgrade in packages.upgradable:
        yield Recommendation(
            rule=Rule.SECURITY_UPDATE if upgrade.security else Rule.UPDATE,
            subject=upgrade.name,
            group="security" if upgrade.security else "updates",
            confidence="certain",
            evidence={"current": upgrade.current, "candidate": upgrade.candidate},
            step=package_step(upgrade.name, "latest"),
        )


def _cleanup(inputs: HygieneInputs) -> Iterable[Recommendation]:
    packages = inputs.document.sections.packages
    if packages is None:
        return
    for name in packages.autoremovable:
        detail = packages.packages.get(name)
        if _is_guarded(name, detail, inputs):
            continue
        size = _mb(detail.size_kb) if detail else None
        yield Recommendation(
            rule=Rule.AUTOREMOVE,
            subject=name,
            group="cleanup",
            confidence="certain",
            evidence={"version": detail.version if detail else "", "size_mb": size},
            step=package_step(name, "absent"),
            saves_mb=size,
        )
    for name in packages.residual_configs:
        yield Recommendation(
            rule=Rule.RESIDUAL_CONFIG,
            subject=name,
            group="cleanup",
            confidence="certain",
            evidence={"state": "config-files"},
            step=package_step(name, "purged"),
        )


def _old_kernels(inputs: HygieneInputs) -> Iterable[Recommendation]:
    kernels = inputs.document.sections.kernels
    packages = inputs.document.sections.packages
    if kernels is None or packages is None or not kernels.running or len(kernels.installed) < 2:
        return
    newest = max(kernels.installed, key=_version_key)
    for version in kernels.installed:
        name = f"{_KERNEL_IMAGE}{version}"
        if version in (kernels.running, newest) or name not in packages.packages:
            continue
        detail = packages.packages[name]
        if _is_guarded(name, detail, inputs):
            continue
        size = _mb(detail.size_kb)
        yield Recommendation(
            rule=Rule.OLD_KERNEL,
            subject=name,
            group="cleanup",
            confidence="certain",
            evidence={"running": kernels.running, "newest": newest, "size_mb": size},
            step=package_step(name, "absent"),
            saves_mb=size,
        )


def _reboot(inputs: HygieneInputs) -> Iterable[Recommendation]:
    reboot = inputs.document.sections.reboot_required
    if reboot is not None and reboot.required:
        yield Recommendation(
            rule=Rule.REBOOT_PENDING,
            subject="reboot",
            group="updates",
            confidence="certain",
            evidence={"packages": sorted(reboot.packages)},
        )


def _unused(inputs: HygieneInputs) -> Iterable[Recommendation]:
    packages = inputs.document.sections.packages
    last = inputs.document.sections.last_used
    if packages is None or last is None or not last.atime_tracked:
        return
    for name, usage in sorted(last.items.items()):
        detail = packages.packages.get(name)
        if (
            detail is None
            or usage.atime is None
            or usage.files == 0
            or usage.running
            or inputs.now - usage.atime < UNUSED_AFTER
            or _is_guarded(name, detail, inputs)
        ):
            continue
        size = _mb(detail.size_kb)
        large = size > LARGE_MB
        yield Recommendation(
            rule=Rule.LARGE_UNUSED if large else Rule.UNUSED_PROGRAM,
            subject=name,
            group="maybe_unused",
            confidence="likely",
            evidence={"last_used": usage.atime.isoformat(), "files": usage.files, "size_mb": size},
            step=package_step(name, "absent"),
            saves_mb=size,
        )


def _duplicate_runtimes(inputs: HygieneInputs) -> Iterable[Recommendation]:
    packages = inputs.document.sections.packages
    if packages is None:
        return
    runtimes = sorted(name for name in packages.packages if _PYTHON_RUNTIME.match(name))
    if len(runtimes) > 1:
        yield Recommendation(
            rule=Rule.DUPLICATE_RUNTIME,
            subject="python3",
            group="maybe_unused",
            confidence="possible",
            evidence={"runtimes": runtimes},
        )


def _database_ports(inputs: HygieneInputs) -> Iterable[Recommendation]:
    seen: set[int] = set()
    for socket in inputs.listening:
        if socket.public and socket.port in DATABASE_PORTS and socket.port not in seen:
            seen.add(socket.port)
            yield Recommendation(
                rule=Rule.PUBLIC_DATABASE_PORT,
                subject=f"{socket.proto}/{socket.port}",
                group="exposure",
                confidence="certain",
                evidence={"port": socket.port, "process": socket.process},
            )


def _old_images(inputs: HygieneInputs) -> Iterable[Recommendation]:
    images = inputs.document.sections.images
    containers = inputs.document.sections.containers
    if images is None:
        return
    used_ids = {item.image_id for item in containers.items} if containers else set()
    used_names = {item.image for item in containers.items} if containers else set()
    stale: list[dict[str, Any]] = []
    for image in images.items:
        created = _parsed(image.created)
        if (
            created is None
            or inputs.now - created < OLD_IMAGE_AFTER
            or image.id in used_ids
            or any(tag in used_names for tag in image.tags)
        ):
            continue
        stale.append({"id": image.id, "tags": image.tags, "size_mb": image.size_mb})
    if stale:
        stale.sort(key=lambda item: (-item["size_mb"], item["id"]))
        total = sum(item["size_mb"] for item in stale)
        yield Recommendation(
            rule=Rule.OLD_DOCKER_IMAGES,
            subject="docker",
            group="cleanup",
            confidence="likely",
            evidence={"count": len(stale), "size_mb": total, "images": stale[:10]},
            saves_mb=total,
        )
