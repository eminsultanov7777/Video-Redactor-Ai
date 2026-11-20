"""Fixed-point cost estimation for provider-reported token counts only."""

from __future__ import annotations

SQLITE_INT64_MAX = (1 << 63) - 1
TOKENS_PER_PRICE_UNIT = 1_000_000


class CostOverflowError(OverflowError):
    """A valid Python integer cost cannot be persisted in SQLite INTEGER."""


def calculate_cost_nano_units(
    *,
    input_tokens: int | None,
    output_tokens: int | None,
    cached_input_tokens: int | None,
    input_price_nano_units_per_million: int | None,
    output_price_nano_units_per_million: int | None,
    cached_input_price_nano_units_per_million: int | None,
) -> int | None:
    """Return known configured-price cost or ``None`` when a required fact is unknown.

    Prices are integer nano-currency-units per million tokens; the returned
    amount is integer nano-currency-units. Cached input, when reported, is a
    subset of input tokens and requires an explicit cached-input rate when its
    count is nonzero. A missing cached count is not invented; the full reported
    input count is priced at the ordinary input rate per the M2 schema contract.
    Round once, half up, after summing integer numerators.
    """
    counts = (input_tokens, output_tokens, cached_input_tokens)
    prices = (
        input_price_nano_units_per_million,
        output_price_nano_units_per_million,
        cached_input_price_nano_units_per_million,
    )
    for count in counts:
        if count is not None and (type(count) is not int or count < 0):
            raise ValueError("token counts must be non-negative integers or unavailable")
    for price in prices:
        if price is not None and (type(price) is not int or price < 0):
            raise ValueError("prices must be non-negative integers or unavailable")

    if input_tokens is None or output_tokens is None:
        return None
    if input_price_nano_units_per_million is None or output_price_nano_units_per_million is None:
        return None

    cached = 0 if cached_input_tokens is None else cached_input_tokens
    if cached > input_tokens:
        raise ValueError("cached input token count cannot exceed input tokens")
    if cached and cached_input_price_nano_units_per_million is None:
        return None

    non_cached_input = input_tokens - cached
    numerator = (
        non_cached_input * input_price_nano_units_per_million
        + output_tokens * output_price_nano_units_per_million
    )
    if cached:
        # The non-null check above makes this a plain integer operation.
        numerator += cached * int(cached_input_price_nano_units_per_million)

    if numerator > SQLITE_INT64_MAX:
        raise CostOverflowError("intermediate cost exceeds SQLite INTEGER range")
    cost = (numerator + TOKENS_PER_PRICE_UNIT // 2) // TOKENS_PER_PRICE_UNIT
    if cost > SQLITE_INT64_MAX:
        raise CostOverflowError("calculated cost exceeds SQLite INTEGER range")
    return cost
