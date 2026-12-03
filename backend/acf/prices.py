"""What model calls cost, in integer micro-dollars (millionths of a dollar).

A model's price is the admin's (the model_prices table), else the default next to the models list
(acf.models.PRICES), else none: such a call costs 0 and the model is listed by `unpriced()`.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select

from acf import models
from acf.db import ModelPrice, UsageEvent, session_scope
from acf.models import Price

PER = 1_000_000  # prices are per million tokens


@dataclass(frozen=True)
class Tokens:
    """One call's tokens, as four disjoint counts: `input` is the input neither read from nor written to the
    provider's cache."""

    input: int = 0
    output: int = 0
    cache_read: int = 0
    cache_write: int = 0


def price_for(model_key: str) -> Price | None:
    """The price of a model ("provider:model"): the admin's, else the default, else None."""
    with session_scope() as db:
        row = db.get(ModelPrice, model_key)
        if row is not None:
            return Price(row.input_micros, row.output_micros, row.cache_read_micros, row.cache_write_micros)
    return models.PRICES.get(model_key)


def cost_micros(price: Price | None, tokens: Tokens) -> int:
    """The cost in micro-dollars, rounded half up once for the whole call (never per kind of token)."""
    if price is None:
        return 0
    total = (
        tokens.input * price.input
        + tokens.output * price.output
        + tokens.cache_read * price.cache_read
        + tokens.cache_write * price.cache_write
    )
    return (total + PER // 2) // PER


def unpriced() -> list[str]:
    """Models with no price: those in the catalogue and those the ledger has calls for."""
    with session_scope() as db:
        used = {f"{p}:{m}" for p, m in db.execute(select(UsageEvent.provider, UsageEvent.model).distinct())}
        overridden = set(db.scalars(select(ModelPrice.model)))
    keys = used | {m.key for m in models.catalogue()}
    return sorted(k for k in keys if k not in overridden and k not in models.PRICES)
