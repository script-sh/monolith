from __future__ import annotations

from pathlib import Path

import yaml

COMPOSE = Path(__file__).resolve().parents[2] / "docker-compose.yml"


def test_only_the_api_and_the_worker_go_through_pgbouncer() -> None:
    """SPEED_AND_SIGHT_SPEC SS5: jobs hold session advisory locks and migrations need a session,
    so transaction pooling under either would leave a lock on a pooled connection forever."""
    services = yaml.safe_load(COMPOSE.read_text())["services"]
    hosts = {
        name: services[name]["environment"]["POSTGRES_HOST"]
        for name in ("api", "worker", "jobs", "migrator")
    }

    assert hosts == {"api": "pgbouncer", "worker": "pgbouncer", "jobs": "db", "migrator": "db"}
    assert services["pgbouncer"]["environment"]["POOL_MODE"] == "transaction"
