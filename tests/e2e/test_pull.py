"""`GET /pull/{id}` over HTTP, which is the only level these assertions mean anything at.

The rule this endpoint lives under - never answer JSON, because the body is piped into a shell -
cannot be checked anywhere else: several of the ways JSON could escape come from the framework
rather than from the handler, and only a real request exercises them.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from uuid import UUID

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from src.app.application.playbooks.services.pull_throttle import PullThrottle
from src.app.core.errors.base import TooManyRequestsError
from tests.e2e.conftest import AUTH, registration

if TYPE_CHECKING:
    import httpx

pytestmark = pytest.mark.integration

PLAYBOOKS = "/api/v1/playbooks"


def package(name: str) -> dict[str, Any]:
    return {"payload": {"module": "package", "name": name}}


async def sign_in(client: httpx.AsyncClient, **overrides: object) -> dict[str, str]:
    response = await client.post(f"{AUTH}/register", json=registration(**overrides))
    assert response.status_code == 201, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


async def publish(client: httpx.AsyncClient, headers: dict[str, str]) -> tuple[str, str]:
    created = await client.post(
        PLAYBOOKS,
        headers=headers,
        json={"title": "Nginx", "os_target": "ubuntu", "steps": [package("nginx")]},
    )
    assert created.status_code == 201, created.text
    body = created.json()
    return body["id"], body["current_version"]["id"]


def assert_is_commented(response: httpx.Response) -> None:
    """The whole point of the endpoint's error contract: a pipeline that ignores the status
    code must execute nothing. Every line a comment is what guarantees that."""
    assert response.headers["content-type"].startswith("text/plain")
    assert response.text.strip()
    for line in response.text.splitlines():
        assert line.startswith("#"), response.text


class TestServingAScript:
    async def test_a_pinned_link_serves_the_stored_script(self, client: httpx.AsyncClient) -> None:
        headers = await sign_in(client)
        _, version_id = await publish(client, headers)

        pulled = await client.get(f"/pull/{version_id}")

        assert pulled.status_code == 200
        assert pulled.headers["content-type"].startswith("text/x-shellscript")
        assert pulled.headers["cache-control"] == "private, no-cache"
        assert pulled.headers["x-content-type-options"] == "nosniff"
        assert pulled.text.startswith("#!/usr/bin/env bash\nset -euo pipefail\n")
        assert "apt-get install -y -- nginx" in pulled.text

    async def test_no_credentials_are_needed(self, client: httpx.AsyncClient) -> None:
        headers = await sign_in(client)
        _, version_id = await publish(client, headers)

        pulled = await client.get(f"/pull/{version_id}", headers={"Authorization": ""})

        assert pulled.status_code == 200

    async def test_a_matching_etag_answers_304_with_no_body(
        self, client: httpx.AsyncClient
    ) -> None:
        headers = await sign_in(client)
        _, version_id = await publish(client, headers)
        first = await client.get(f"/pull/{version_id}")

        again = await client.get(
            f"/pull/{version_id}", headers={"If-None-Match": first.headers["etag"]}
        )

        assert again.status_code == 304
        assert again.text == ""


class TestWhatIsNotServed:
    async def test_a_malformed_id_answers_a_commented_404(self, client: httpx.AsyncClient) -> None:
        """A `UUID`-typed path parameter would make FastAPI raise before the handler runs, and
        the global handler for that answers JSON - into a shell, for a link that lost one
        character in a copy-paste.
        """
        pulled = await client.get("/pull/not-a-uuid")

        assert pulled.status_code == 404
        assert_is_commented(pulled)

    async def test_an_unknown_id_answers_a_commented_404(self, client: httpx.AsyncClient) -> None:
        pulled = await client.get("/pull/11111111-2222-3333-4444-555555555555")

        assert pulled.status_code == 404
        assert_is_commented(pulled)

    async def test_a_non_get_answers_a_commented_405(self, client: httpx.AsyncClient) -> None:
        """Declaring `methods=["GET", "HEAD"]` is what *causes* Starlette to raise its own 405
        into the global JSON handler, so the route takes every method and answers this itself.
        """
        pulled = await client.post("/pull/11111111-2222-3333-4444-555555555555")

        assert pulled.status_code == 405
        assert_is_commented(pulled)

    @pytest.mark.parametrize(
        "path",
        [
            "/pull/11111111-2222-3333-4444-555555555555/",
            "/pull",
            "/pull/",
            "/pull/a/b",
        ],
    )
    async def test_every_near_miss_answers_a_commented_404(
        self, client: httpx.AsyncClient, path: str
    ) -> None:
        """`curl …/pull | bash` is the link somebody truncates by accident. Without a route of
        our own for these, Starlette answers its own 404 through the global handler, which is
        JSON - piped straight into a shell.
        """
        pulled = await client.get(path)

        assert pulled.status_code == 404
        assert_is_commented(pulled)

    async def test_a_deleted_playbook_answers_410_and_not_404(
        self, client: httpx.AsyncClient
    ) -> None:
        """Deleting revokes every version, and the documented answer for a revoked version is
        410. Resolving through the owner-facing loader, which filters deleted playbooks, would
        make that unreachable for the commonest cause of revocation.
        """
        headers = await sign_in(client)
        playbook_id, version_id = await publish(client, headers)

        deleted = await client.post(
            f"{PLAYBOOKS}/{playbook_id}/delete", headers=headers, json={"confirm_title": "Nginx"}
        )
        assert deleted.status_code == 204

        pulled = await client.get(f"/pull/{version_id}")

        assert pulled.status_code == 410
        assert_is_commented(pulled)


class TestTheFailurePaths:
    async def test_a_version_the_gate_never_checked_answers_409(
        self, client: httpx.AsyncClient, migrated_url: str
    ) -> None:
        """The case this whole design exists for: a version minted before the gate existed has
        no stored script, so there is nothing to serve and nothing anybody checked. Simulated
        by deleting the row, which is the only way to produce that state now.
        """
        headers = await sign_in(client)
        _, version_id = await publish(client, headers)

        engine = create_async_engine(migrated_url)
        try:
            async with engine.begin() as connection:
                await connection.execute(
                    text("DELETE FROM compiled_scripts WHERE version_id = :v"),
                    {"v": UUID(version_id)},
                )
        finally:
            await engine.dispose()

        pulled = await client.get(f"/pull/{version_id}")

        assert pulled.status_code == 409
        assert_is_commented(pulled)

    async def test_a_throttled_caller_gets_429_and_not_500(
        self, client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The guard catches everything, so deleting the 429 branch would turn a throttled
        caller into a commented 500 and nothing else would notice - the status is the only
        thing a pipeline can act on, and the retry delay is the only thing it can act *with*.
        """

        async def refuse(self: PullThrottle, *, client_ip: str | None) -> None:
            raise TooManyRequestsError("too many", 42)

        monkeypatch.setattr(PullThrottle, "check", refuse)

        pulled = await client.get("/pull/11111111-2222-3333-4444-555555555555")

        assert pulled.status_code == 429
        assert "42" in pulled.text
        assert_is_commented(pulled)

    async def test_head_serves_the_headers_without_a_body(self, client: httpx.AsyncClient) -> None:
        headers = await sign_in(client)
        _, version_id = await publish(client, headers)

        pulled = await client.head(f"/pull/{version_id}")

        assert pulled.status_code == 200
        assert pulled.headers["cache-control"] == "private, no-cache"
        assert pulled.text == ""


class TestWhatTheOwnerSees:
    async def test_a_freshly_published_version_reports_itself_pullable(
        self, client: httpx.AsyncClient
    ) -> None:
        """Without this the first sign that a version is not servable would be a stranger's
        curl answering 409. Every owner-facing shape carries it, because the version object is
        the same one in all of them.
        """
        headers = await sign_in(client)
        playbook_id, version_id = await publish(client, headers)

        detail = await client.get(f"{PLAYBOOKS}/{playbook_id}", headers=headers)
        listed = await client.get(PLAYBOOKS, headers=headers)
        history = await client.get(f"{PLAYBOOKS}/{playbook_id}/versions", headers=headers)
        one = await client.get(f"/api/v1/versions/{version_id}", headers=headers)

        assert detail.json()["current_version"]["pullable"] is True
        assert listed.json()["items"][0]["current_version"]["pullable"] is True
        assert history.json()["items"][0]["pullable"] is True
        assert one.json()["pullable"] is True


class TestOrderingAndCaching:
    async def test_a_revoked_private_version_answers_410_and_not_404(
        self, client: httpx.AsyncClient
    ) -> None:
        """The ordering test. Revocation is evaluated before visibility, so a deleted playbook
        answers 410 whether it was public or private - and this is the case that proves the
        order, because a public playbook answers 410 under either arrangement.

        The cost is stated rather than hidden: a revoked private version confirms it existed.
        That is accepted, and it narrows "a private playbook is never confirmed" to a live one.
        """
        headers = await sign_in(client)
        playbook_id, version_id = await publish(client, headers)
        closed = await client.patch(
            f"{PLAYBOOKS}/{playbook_id}/access", headers=headers, json={"visibility": "private"}
        )
        assert closed.status_code == 200, closed.text
        assert closed.json()["visibility"] == "private"

        live = await client.get(f"/pull/{version_id}")
        assert live.status_code == 404, "a live private version must not be confirmed"

        deleted = await client.post(
            f"{PLAYBOOKS}/{playbook_id}/delete", headers=headers, json={"confirm_title": "Nginx"}
        )
        assert deleted.status_code == 204

        pulled = await client.get(f"/pull/{version_id}")

        assert pulled.status_code == 410
        assert_is_commented(pulled)

    async def test_a_revoked_version_answers_410_even_to_a_matching_etag(
        self, client: httpx.AsyncClient
    ) -> None:
        """Revalidation is the whole value of `no-cache`. Comparing the ETag before the
        revocation check - the natural "cheapest first" instinct - would hand a cached client a
        304 forever for a script it may no longer pull.
        """
        headers = await sign_in(client)
        playbook_id, version_id = await publish(client, headers)
        first = await client.get(f"/pull/{version_id}")
        etag = first.headers["etag"]

        deleted = await client.post(
            f"{PLAYBOOKS}/{playbook_id}/delete", headers=headers, json={"confirm_title": "Nginx"}
        )
        assert deleted.status_code == 204

        pulled = await client.get(f"/pull/{version_id}", headers={"If-None-Match": etag})

        assert pulled.status_code == 410
        assert_is_commented(pulled)


class TestTheLatestLink:
    async def test_it_serves_the_current_version_once_the_owner_turns_it_on(
        self, client: httpx.AsyncClient
    ) -> None:
        headers = await sign_in(client)
        playbook_id, _ = await publish(client, headers)
        opened = await client.patch(
            f"{PLAYBOOKS}/{playbook_id}/access",
            headers=headers,
            json={"latest_link_enabled": True},
        )
        assert opened.status_code == 200, opened.text

        pulled = await client.get(f"/pull/{playbook_id}")

        assert pulled.status_code == 200
        assert pulled.headers["cache-control"] == "no-store"
        assert "apt-get install -y -- nginx" in pulled.text

    async def test_enabling_the_latest_link_leaves_visibility_alone(
        self, client: httpx.AsyncClient
    ) -> None:
        """Two independent access decisions. A PATCH that omits one must not write it back
        from a value read a moment earlier, which is why the UPDATE is targeted.
        """
        headers = await sign_in(client)
        playbook_id, _ = await publish(client, headers)
        await client.patch(
            f"{PLAYBOOKS}/{playbook_id}/access", headers=headers, json={"visibility": "private"}
        )

        opened = await client.patch(
            f"{PLAYBOOKS}/{playbook_id}/access",
            headers=headers,
            json={"latest_link_enabled": True},
        )

        assert opened.json()["visibility"] == "private"
        assert opened.json()["latest_link_enabled"] is True

    async def test_a_playbook_id_is_not_a_live_url_until_its_owner_says_so(
        self, client: httpx.AsyncClient
    ) -> None:
        """Otherwise shipping this endpoint would turn every playbook id ever issued into a
        moving link, including the creation time a uuid7 carries.
        """
        headers = await sign_in(client)
        playbook_id, _ = await publish(client, headers)

        pulled = await client.get(f"/pull/{playbook_id}")

        assert pulled.status_code == 404
        assert_is_commented(pulled)
