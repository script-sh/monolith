from __future__ import annotations

import asyncio
import json
import uuid
from decimal import Decimal
from typing import TYPE_CHECKING, Any

import httpx
import pytest
import respx

from src.app.application.ai.budget import BudgetExceededError
from src.app.application.ai.errors import InsufficientFundsError
from src.app.application.common.ports.ai_ledger import Reservation
from src.app.application.common.ports.ai_models import Caller, ProviderError, Route, RouteSource
from src.app.domain.ai.assignments import Purpose
from src.app.domain.ai.providers import ProviderFailure, ProviderKind
from src.app.infrastructure.ai.adapters import LangChainStepGenerator, StructuredAsker
from src.app.infrastructure.ai.balance import OpenRouterBalance
from src.app.infrastructure.ai.clients import Transport
from src.app.infrastructure.ai.model_clients import ModelClients
from tests.ai_doubles import WORKSPACE, RecordingLedger
from tests.unit.ai.test_ai_adapters import (
    BOX,
    ENVELOPE,
    PUBLIC,
    provider,
    request,
)
from tests.unit.ai.test_ai_probe import completion, resolving
from tests.unit.application.fakes import FakeCache

if TYPE_CHECKING:
    from src.app.domain.ai.providers import Provider

CHAT = f"https://{PUBLIC}/api/v1/chat/completions"
KEY_URL = f"https://{PUBLIC}/api/v1/key"
HELD = Decimal("0.05")


class Fresh(RecordingLedger):
    def __init__(self, *, refuse_after: int | None = None, **options: Any) -> None:
        super().__init__(**options)
        self.refuse_after = refuse_after
        self.made: list[uuid.UUID] = []

    async def reserve(self, route: Route, caller: Caller, prompt_chars: int) -> Reservation | None:
        if self.refuse_after is not None and len(self.made) >= self.refuse_after:
            self.refusal = BudgetExceededError()
        self.reservation = Reservation(uuid.uuid4(), HELD)
        made = await super().reserve(route, caller, prompt_chars)
        if made is not None:
            self.made.append(made.id)
        return made


def route_of(
    found: Provider,
    input_usd_per_mtok: Decimal | None = None,
    output_usd_per_mtok: Decimal | None = None,
) -> Route:
    return Route(
        source=RouteSource.WORKSPACE,
        workspace_id=WORKSPACE,
        purpose=Purpose.GENERATE,
        kind=found.kind,
        model="vendor/m",
        max_output_tokens=512,
        identity="x",
        provider_id=found.id,
        input_usd_per_mtok=input_usd_per_mtok,
        output_usd_per_mtok=output_usd_per_mtok,
    )


def generator(found: Provider, ledger: RecordingLedger, route: Route | None = None) -> Any:
    transport = Transport(
        allow_private=False, resolver=resolving(PUBLIC), is_public=lambda address: address == PUBLIC
    )

    async def lookup(workspace_id: Any, provider_id: Any) -> Provider | None:
        return found

    clients = ModelClients(
        lookup,
        BOX,
        transport,
        None,
        ledger,
        OpenRouterBalance(FakeCache(), transport),
        timeout_seconds=5,
    )
    asker = StructuredAsker(clients, route or route_of(found), Caller(user_id=1))
    return LangChainStepGenerator(asker)


def answered(**usage: Any) -> httpx.Response:
    return httpx.Response(200, json=completion(ENVELOPE, **usage))


@respx.mock(assert_all_mocked=True)
async def test_openrouter_cost_is_asked_for_and_read_from_the_recorded_answer(
    respx_mock: respx.MockRouter,
) -> None:
    found = provider(ProviderKind.OPENROUTER)
    ledger = Fresh()
    chat = respx_mock.post(CHAT).respond(
        json=completion(ENVELOPE, cost=0.00123, prompt_tokens=11, completion_tokens=7)
    )

    await generator(found, ledger).generate(request())

    sent = json.loads(chat.calls.last.request.content)
    (entry, released), *rest = ledger.settled
    assert sent["usage"] == {"include": True}
    assert (entry.cost_usd, entry.cost_estimated, entry.outcome) == (
        Decimal("0.00123"),
        False,
        "ok",
    )
    assert (entry.input_tokens, entry.output_tokens, entry.user_id) == (11, 7, 1)
    assert ledger.reservation is not None
    assert released == ledger.reservation.id
    assert not rest
    assert ledger.succeeded == [found.id]


@respx.mock(assert_all_mocked=True)
async def test_an_openrouter_answer_without_cost_counts_at_the_estimate(
    respx_mock: respx.MockRouter,
) -> None:
    found = provider(ProviderKind.OPENROUTER)
    ledger = Fresh()
    respx_mock.post(CHAT).respond(json=completion(ENVELOPE))

    await generator(found, ledger).generate(request())

    entry = ledger.settled[0][0]
    assert (entry.cost_usd, entry.cost_estimated) == (HELD, True)


@respx.mock(assert_all_mocked=True)
async def test_prices_turn_tokens_into_the_cost_when_the_provider_reports_none(
    respx_mock: respx.MockRouter,
) -> None:
    found = provider(ProviderKind.OPENROUTER)
    ledger = Fresh()
    respx_mock.post(CHAT).respond(
        json=completion(ENVELOPE, prompt_tokens=1000, completion_tokens=500)
    )
    priced = route_of(found, input_usd_per_mtok=Decimal(2), output_usd_per_mtok=Decimal(10))

    await generator(found, ledger, priced).generate(request())

    entry = ledger.settled[0][0]
    assert (entry.cost_usd, entry.cost_estimated) == (Decimal("0.007"), False)
    assert (entry.input_usd_per_mtok, entry.output_usd_per_mtok) == (Decimal(2), Decimal(10))


async def test_the_row_keeps_the_prices_it_was_costed_at(respx_mock: respx.MockRouter) -> None:
    found = provider(ProviderKind.OPENROUTER)
    ledger = Fresh()
    respx_mock.post(CHAT).respond(
        json=completion(ENVELOPE, prompt_tokens=1200, completion_tokens=800)
    )
    priced = route_of(found, input_usd_per_mtok=Decimal(3), output_usd_per_mtok=Decimal(15))

    await generator(found, ledger, priced).generate(request())

    entry = ledger.settled[0][0]
    assert entry.cost_usd == Decimal("0.0156")
    assert (entry.input_usd_per_mtok, entry.output_usd_per_mtok) == (Decimal(3), Decimal(15))


@pytest.mark.parametrize(
    ("failure", "counted"),
    [
        (httpx.ReadTimeout("slow"), HELD),
        (httpx.RemoteProtocolError("cut"), HELD),
        (httpx.ConnectError("refused"), Decimal(0)),
        (httpx.ConnectTimeout("never connected"), Decimal(0)),
    ],
)
@respx.mock(assert_all_mocked=True)
async def test_a_timeout_after_the_send_counts_the_estimate_and_a_connect_error_counts_zero(
    respx_mock: respx.MockRouter, failure: Exception, counted: Decimal
) -> None:
    found = provider(ProviderKind.OPENROUTER)
    ledger = Fresh()
    respx_mock.post(CHAT).mock(side_effect=failure)

    with pytest.raises(ProviderError):
        await generator(found, ledger).generate(request())

    amounts = {entry.cost_usd for entry, _ in ledger.settled}
    assert amounts == {counted}
    assert {entry.outcome for entry, _ in ledger.settled} == {"provider_down"}


@respx.mock(assert_all_mocked=True)
async def test_a_call_with_no_reservation_records_a_null_cost(
    respx_mock: respx.MockRouter,
) -> None:
    found = provider(ProviderKind.OPENROUTER)
    ledger = RecordingLedger()
    respx_mock.post(CHAT).mock(side_effect=httpx.ReadTimeout("slow"))

    with pytest.raises(ProviderError):
        await generator(found, ledger).generate(request())

    entry, released = ledger.settled[0]
    assert (entry.cost_usd, entry.outcome, released) == (None, "provider_down", None)


@respx.mock(assert_all_mocked=True)
async def test_every_request_reserves_and_settles_by_its_own_run(
    respx_mock: respx.MockRouter,
) -> None:
    found = provider(ProviderKind.OPENROUTER)
    ledger = Fresh()
    rejected = httpx.Response(400, json={"error": {"message": "'temperature' is unsupported"}})
    respx_mock.post(CHAT).mock(side_effect=[rejected, answered()])
    await generator(found, ledger).generate(request())

    assert len(ledger.made) == 2
    assert [released for _, released in ledger.settled] == ledger.made
    assert ledger.settled[0][0].cost_usd == Decimal(0)
    assert ledger.failed == []


@respx.mock(assert_all_mocked=True)
async def test_a_second_request_refused_by_the_budget_is_a_payment_error_and_sends_nothing(
    respx_mock: respx.MockRouter,
) -> None:
    found = provider(ProviderKind.OPENROUTER)
    ledger = Fresh(refuse_after=1)
    rejected = httpx.Response(400, json={"error": {"message": "'temperature' is unsupported"}})
    chat = respx_mock.post(CHAT).mock(side_effect=[rejected, answered()])
    with pytest.raises(BudgetExceededError):
        await generator(found, ledger).generate(request())

    assert chat.call_count == 1


@respx.mock(assert_all_mocked=True)
async def test_a_settle_that_raises_still_returns_the_draft_and_an_error_keeps_its_own_reason(
    respx_mock: respx.MockRouter,
) -> None:
    found = provider(ProviderKind.OPENROUTER)
    ledger = Fresh(settle_failure=RuntimeError("database gone"))
    chat = respx_mock.post(CHAT).mock(side_effect=[answered(), httpx.Response(402, json={})])

    answer = await generator(found, ledger).generate(request())
    with pytest.raises(ProviderError) as refused:
        await generator(found, ledger).generate(request())

    assert answer.title == "Web"
    assert refused.value.reason is ProviderFailure.INSUFFICIENT_FUNDS
    assert chat.call_count == 2


@respx.mock(assert_all_mocked=True)
async def test_a_cancelled_settle_is_not_swallowed(respx_mock: respx.MockRouter) -> None:
    found = provider(ProviderKind.OPENROUTER)
    ledger = Fresh(settle_failure=asyncio.CancelledError())
    respx_mock.post(CHAT).respond(json=completion(ENVELOPE))

    with pytest.raises(asyncio.CancelledError):
        await generator(found, ledger).generate(request())


@pytest.mark.parametrize(
    ("status", "moved"),
    [
        (401, ProviderFailure.INVALID_KEY),
        (402, ProviderFailure.INSUFFICIENT_FUNDS),
        (503, ProviderFailure.PROVIDER_DOWN),
        (400, None),
    ],
)
@respx.mock(assert_all_mocked=True)
async def test_a_real_failed_call_moves_the_status_except_a_rejected_request(
    respx_mock: respx.MockRouter, status: int, moved: ProviderFailure | None
) -> None:
    found = provider(ProviderKind.OPENROUTER)
    ledger = Fresh()
    respx_mock.post(CHAT).mock(
        return_value=httpx.Response(status, json={"error": {"message": "x"}})
    )

    with pytest.raises(ProviderError):
        await generator(found, ledger).generate(request())

    assert [failure for _, failure in ledger.failed] == ([] if moved is None else [moved])
    assert ledger.succeeded == []


@respx.mock(assert_all_mocked=True, assert_all_called=False)
async def test_a_refused_reservation_sends_no_request(respx_mock: respx.MockRouter) -> None:
    found = provider(ProviderKind.OPENROUTER)
    ledger = Fresh(refusal=BudgetExceededError())
    chat = respx_mock.post(CHAT).respond(json=completion(ENVELOPE))

    with pytest.raises(BudgetExceededError):
        await generator(found, ledger).generate(request())

    assert chat.call_count == 0
    assert ledger.settled == []


@respx.mock(assert_all_mocked=True, assert_all_called=False)
async def test_an_empty_openrouter_balance_refuses_before_reserving_and_marks_the_provider(
    respx_mock: respx.MockRouter,
) -> None:
    found = provider(ProviderKind.OPENROUTER)
    ledger = Fresh()
    respx_mock.get(KEY_URL).respond(json={"data": {"limit_remaining": 0}})
    chat = respx_mock.post(CHAT).respond(json=completion(ENVELOPE))

    with pytest.raises(InsufficientFundsError):
        await generator(found, ledger).generate(request())

    assert chat.call_count == 0
    assert ledger.reserved == []
    assert ledger.failed == [(found.id, ProviderFailure.INSUFFICIENT_FUNDS)]


@respx.mock(assert_all_mocked=True)
async def test_an_unreachable_balance_check_fails_open(respx_mock: respx.MockRouter) -> None:
    found = provider(ProviderKind.OPENROUTER)
    ledger = Fresh()
    respx_mock.get(KEY_URL).mock(side_effect=httpx.ConnectError("down"))
    respx_mock.post(CHAT).respond(json=completion(ENVELOPE))

    answer = await generator(found, ledger).generate(request())

    assert answer.title == "Web"
