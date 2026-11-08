from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from langchain_core.outputs import LLMResult


@dataclass(frozen=True, slots=True)
class TokenUsage:
    input_tokens: int | None = None
    output_tokens: int | None = None
    cost_usd: Decimal | None = None


def decimal_of(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = Decimal(str(value))
    except InvalidOperation:
        return None
    return parsed if parsed.is_finite() else None


def count_of(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def cost_in(metadata: Any) -> Decimal | None:
    if not isinstance(metadata, dict):
        return None
    usage = metadata.get("token_usage")
    return decimal_of(usage.get("cost")) if isinstance(usage, dict) else None


def usage_of(response: LLMResult) -> TokenUsage:
    message: Any = None
    for generations in response.generations:
        for generation in generations:
            message = getattr(generation, "message", None)
            if message is not None:
                break
    tokens = getattr(message, "usage_metadata", None) or {}
    cost = cost_in(getattr(message, "response_metadata", None))
    if cost is None:
        cost = cost_in(response.llm_output)
    return TokenUsage(
        input_tokens=count_of(tokens.get("input_tokens")),
        output_tokens=count_of(tokens.get("output_tokens")),
        cost_usd=cost,
    )
