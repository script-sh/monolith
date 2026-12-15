"""`DEPLOY_SPEC.md` P13: a service mounts only the secrets its process reads. A new service, or a
secret added to one, has to be named here."""

from __future__ import annotations

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
COMPOSE = ROOT / "docker-compose.yml"
MIGRATIONS = ROOT / "src" / "app" / "infrastructure" / "persistence" / "migrations" / "versions"

MOUNTED = {
    "api": {
        "postgres_app_password",
        "jwt_secret_key",
        "redis_password",
        "smtp_password",
        "signing_key",
        "mfa_key",
        "provider_key",
        "github_client_secret",
        "google_client_secret",
        "generation_api_key",
        "assistant_key",
    },
    "mcp": {
        "postgres_app_password",
        "redis_password",
        "provider_key",
        "generation_api_key",
        "web_search_api_key",
    },
    "worker": {
        "postgres_app_password",
        "redis_password",
        "provider_key",
        "generation_api_key",
        "smtp_password",
        "signing_key",
    },
    "jobs": {"postgres_app_password", "redis_password"},
    "migrator": {"postgres_password"},
    "db": {
        "postgres_superuser_password",
        "postgres_password",
        "postgres_app_password",
        "postgres_assistant_password",
    },
    "redis": {"redis_password", "redis_assistant_password"},
    "pgbouncer": {"postgres_app_password"},
    "assistant": {"postgres_assistant_password", "redis_assistant_password", "assistant_key"},
}


def test_every_service_mounts_exactly_the_secrets_its_process_reads() -> None:
    services = yaml.safe_load(COMPOSE.read_text())["services"]
    mounted = {
        name: {entry if isinstance(entry, str) else entry["source"] for entry in body["secrets"]}
        for name, body in services.items()
        if "secrets" in body
    }

    assert mounted == MOUNTED


def test_every_file_a_migration_reads_from_the_repository_is_in_the_image() -> None:
    """The migrator runs from the API image, which copies `src` and only the files named in
    the Dockerfile; a missing one fails the deploy at `alembic upgrade head`."""
    read = {
        f"docker/postgres-init/{name}"
        for migration in MIGRATIONS.glob("*.py")
        for name in re.findall(r'"postgres-init" / "([^"]+)"', migration.read_text())
    }
    copied = set(re.findall(r"^COPY .* (\S+) \./\1$", (ROOT / "Dockerfile").read_text(), re.M))

    assert "docker/postgres-init/app-grants.sql" in read
    assert read <= copied
