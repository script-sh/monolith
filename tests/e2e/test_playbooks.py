"""The playbook surface over HTTP, against a real database.

Mostly one long flow, because the interesting failures are sequential: a version that should
not have been minted, a link that should have died, a body that carries a field it must not.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest

from src.app.domain.playbooks.entities.playbook_version import MAX_STEPS_PER_VERSION
from tests.e2e.conftest import AUTH, registration

if TYPE_CHECKING:
    import httpx

pytestmark = pytest.mark.integration

PLAYBOOKS = "/api/v1/playbooks"
VERSIONS = "/api/v1/versions"
TITLE = "Nginx on a fresh box"


def package(name: str) -> dict[str, Any]:
    return {"payload": {"module": "package", "name": name}}


async def sign_in(client: httpx.AsyncClient, **overrides: object) -> dict[str, str]:
    response = await client.post(f"{AUTH}/register", json=registration(**overrides))
    assert response.status_code == 201, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


async def create(client: httpx.AsyncClient, headers: dict[str, str], **over: Any) -> httpx.Response:
    body: dict[str, Any] = {
        "title": TITLE,
        "os_target": "ubuntu",
        "steps": [package("nginx")],
    } | over
    return await client.post(PLAYBOOKS, headers=headers, json=body)


class TestTheLifecycle:
    async def test_a_playbook_lives_and_dies(self, client: httpx.AsyncClient) -> None:
        headers = await sign_in(client)

        created = await create(client, headers)
        assert created.status_code == 201, created.text
        playbook_id = created.json()["id"]
        assert created.json()["current_version"]["version_number"] == 1
        # As stored, not as sent: `state` was never supplied, and comes back because it is
        # part of what was hashed.
        assert created.json()["current_version"]["steps"][0]["payload"] == {
            "module": "package",
            "name": "nginx",
            "state": "present",
        }

        fetched = await client.get(f"{PLAYBOOKS}/{playbook_id}", headers=headers)
        assert fetched.status_code == 200
        assert len(fetched.json()["current_version"]["steps"]) == 1

        unchanged = await client.post(
            f"{PLAYBOOKS}/{playbook_id}/versions",
            headers=headers,
            json={"steps": [package("nginx")]},
        )
        assert unchanged.status_code == 409
        assert unchanged.json()["error"]["code"] == "version_unchanged"

        minted = await client.post(
            f"{PLAYBOOKS}/{playbook_id}/versions",
            headers=headers,
            json={"steps": [package("nginx"), package("curl")]},
        )
        assert minted.status_code == 201
        assert minted.json()["version_number"] == 2
        version_id = minted.json()["id"]

        listed = await client.get(PLAYBOOKS, headers=headers)
        assert listed.json()["total"] == 1
        # No steps in a listing: a page of them would carry up to 256 payloads per row.
        assert "steps" not in listed.json()["items"][0]
        assert listed.json()["items"][0]["current_version"]["step_count"] == 2

        history = await client.get(f"{PLAYBOOKS}/{playbook_id}/versions", headers=headers)
        assert history.json()["total"] == 2

        flat = await client.get(f"{VERSIONS}/{version_id}", headers=headers)
        assert flat.status_code == 200
        assert flat.json()["playbook_id"] == playbook_id

        renamed = await client.patch(
            f"{PLAYBOOKS}/{playbook_id}", headers=headers, json={"title": "Renamed"}
        )
        assert renamed.status_code == 200
        assert renamed.json()["title"] == "Renamed"

        mistyped = await client.post(
            f"{PLAYBOOKS}/{playbook_id}/delete", headers=headers, json={"confirm_title": TITLE}
        )
        assert mistyped.status_code == 422
        assert mistyped.json()["error"]["code"] == "confirmation_mismatch"

        deleted = await client.post(
            f"{PLAYBOOKS}/{playbook_id}/delete", headers=headers, json={"confirm_title": "Renamed"}
        )
        assert deleted.status_code == 204

        assert (await client.get(f"{PLAYBOOKS}/{playbook_id}", headers=headers)).status_code == 404
        # The version goes with it: its playbook is gone, so the link reads as missing.
        assert (await client.get(f"{VERSIONS}/{version_id}", headers=headers)).status_code == 404

    async def test_visibility_is_owner_facing_and_never_on_a_version(
        self, client: httpx.AsyncClient
    ) -> None:
        """This used to assert that visibility appeared nowhere at all, which was right while
        the column had no API surface. The pull endpoint changes that: an owner must be able to
        close a playbook, so they must be able to see whether it is open.

        What has **not** changed is that access is a property of the playbook and never of a
        version - freezing it into a version would mean a revoked link kept whatever access it
        had when it was minted.
        """
        headers = await sign_in(client)
        created = await create(client, headers)
        playbook_id = created.json()["id"]
        version_id = created.json()["current_version"]["id"]

        for body in (
            created,
            await client.get(f"{PLAYBOOKS}/{playbook_id}", headers=headers),
            await client.get(PLAYBOOKS, headers=headers),
        ):
            payload = body.json()
            playbook = payload["items"][0] if "items" in payload else payload
            assert playbook["visibility"] == "public", body.url
            assert playbook["latest_link_enabled"] is False, body.url
            assert "visibility" not in json.dumps(playbook["current_version"]), body.url

        for body in (
            await client.get(f"{PLAYBOOKS}/{playbook_id}/versions", headers=headers),
            await client.get(f"{VERSIONS}/{version_id}", headers=headers),
        ):
            assert "visibility" not in json.dumps(body.json()), body.url


class TestSomebodyElses:
    async def test_a_stranger_is_refused_on_every_owned_route(
        self, client: httpx.AsyncClient
    ) -> None:
        """403 rather than 404: the caller is a known actor, so hiding existence buys nothing
        and would make "deleted" and "not yours" the same answer."""
        owner = await sign_in(client)
        created = await create(client, owner)
        playbook_id = created.json()["id"]
        version_id = created.json()["current_version"]["id"]

        stranger = await sign_in(client, email="other@example.com", username="stranger")

        assert (await client.get(f"{PLAYBOOKS}/{playbook_id}", headers=stranger)).status_code == 403
        assert (
            await client.patch(
                f"{PLAYBOOKS}/{playbook_id}", headers=stranger, json={"title": "Mine now"}
            )
        ).status_code == 403
        assert (
            await client.post(
                f"{PLAYBOOKS}/{playbook_id}/versions",
                headers=stranger,
                json={"steps": [package("curl")]},
            )
        ).status_code == 403
        assert (
            await client.post(
                f"{PLAYBOOKS}/{playbook_id}/delete",
                headers=stranger,
                json={"confirm_title": TITLE},
            )
        ).status_code == 403
        assert (
            await client.get(f"{PLAYBOOKS}/{playbook_id}/versions", headers=stranger)
        ).status_code == 403
        assert (await client.get(f"{VERSIONS}/{version_id}", headers=stranger)).status_code == 403

    async def test_a_stranger_s_listing_is_empty(self, client: httpx.AsyncClient) -> None:
        owner = await sign_in(client)
        await create(client, owner)
        stranger = await sign_in(client, email="other@example.com", username="stranger")

        listed = await client.get(PLAYBOOKS, headers=stranger)

        assert listed.json() == {"items": [], "total": 0, "limit": 20, "offset": 0}

    async def test_the_listing_is_headed_by_what_was_touched_last(
        self, client: httpx.AsyncClient
    ) -> None:
        """The only timestamp a row renders is updated_at, so the order has to agree with it:
        ordered by creation, a playbook edited today sits below one untouched for months."""
        headers = await sign_in(client)
        older = (await create(client, headers, title="Older")).json()["id"]
        await create(client, headers, title="Newer")

        renamed = await client.patch(
            f"{PLAYBOOKS}/{older}", headers=headers, json={"title": "Older, edited"}
        )
        assert renamed.status_code == 200

        listed = await client.get(PLAYBOOKS, headers=headers)

        assert [item["title"] for item in listed.json()["items"]] == ["Older, edited", "Newer"]


class TestBoundaries:
    async def test_the_step_ceiling_is_inclusive(self, client: httpx.AsyncClient) -> None:
        headers = await sign_in(client)

        accepted = await create(
            client,
            headers,
            steps=[package(f"pkg{index}") for index in range(MAX_STEPS_PER_VERSION)],
        )

        assert accepted.status_code == 201
        assert accepted.json()["current_version"]["steps"][-1]["index"] == MAX_STEPS_PER_VERSION - 1

    async def test_one_step_past_the_ceiling_is_refused(self, client: httpx.AsyncClient) -> None:
        headers = await sign_in(client)

        refused = await create(
            client,
            headers,
            steps=[package(f"pkg{index}") for index in range(MAX_STEPS_PER_VERSION + 1)],
        )

        assert refused.status_code == 422
        assert any("steps" in field["field"] for field in refused.json()["error"]["fields"])

    async def test_an_empty_version_is_refused(self, client: httpx.AsyncClient) -> None:
        headers = await sign_in(client)

        refused = await create(client, headers, steps=[])

        assert refused.status_code == 422

    async def test_an_oversized_script_is_refused(self, client: httpx.AsyncClient) -> None:
        """The character bound on the field fires first for ASCII, which is the common case;
        the byte bound behind it is what actually enforces the limit on the stored value."""
        headers = await sign_in(client)

        refused = await create(
            client,
            headers,
            steps=[{"payload": {"module": "raw_shell", "script": "x" * (64 * 1024 + 1)}}],
        )

        assert refused.status_code == 422
        assert any("steps" in field["field"] for field in refused.json()["error"]["fields"])

    async def test_an_unknown_module_is_refused(self, client: httpx.AsyncClient) -> None:
        headers = await sign_in(client)

        refused = await create(
            client, headers, steps=[{"payload": {"module": "sorcery", "spell": "fireball"}}]
        )

        assert refused.status_code == 422

    async def test_an_unknown_os_target_is_refused(self, client: httpx.AsyncClient) -> None:
        headers = await sign_in(client)

        refused = await create(client, headers, os_target="plan9")

        assert refused.status_code == 422
        assert refused.json()["error"]["code"] == "invalid_os_target"

    async def test_an_extra_key_in_a_payload_is_refused(self, client: httpx.AsyncClient) -> None:
        """Dropping it would hash the rest and hand back a step the caller did not write."""
        headers = await sign_in(client)

        refused = await create(
            client,
            headers,
            steps=[{"payload": {"module": "package", "name": "nginx", "surprise": "yes"}}],
        )

        assert refused.status_code == 422

    async def test_an_unauthenticated_caller_gets_401(self, client: httpx.AsyncClient) -> None:
        assert (await client.get(PLAYBOOKS)).status_code == 401
