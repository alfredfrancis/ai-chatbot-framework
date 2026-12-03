"""What model calls cost, in integer micro-dollars (millionths of a dollar).

A model's price is the admin's (the model_prices table), else the default next to the models list
(acf.models.PRICES), else none. A billed call to a model with no price costs the highest known rates
(`fallback_price`), so nothing the server's key pays for runs free; its row is flagged `unpriced`, and the
model is listed by `unpriced()` until an admin prices it.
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

    @property
    def prompt(self) -> int:
        """All the input the call sent, cached or not."""
        return self.input + self.cache_read + self.cache_write


def _admin_price(row: ModelPrice) -> Price:
    return Price(row.input_micros, row.output_micros, row.cache_read_micros, row.cache_write_micros)


def price_for(model_key: str) -> Price | None:
    """The price of a model ("provider:model"): the admin's, else the default, else None."""
    with session_scope() as db:
        row = db.get(ModelPrice, model_key)
        if row is not None:
            return _admin_price(row)
    return models.PRICES.get(model_key)


def fallback_price(provider: str) -> Price:
    """What a billed call to a model with no price costs: the highest known rates of the provider's models
    (of all models when none of the provider's has a price), each rate taken on its own."""
    with session_scope() as db:
        known = {**models.PRICES, **{r.model: _admin_price(r) for r in db.scalars(select(ModelPrice))}}
    mine = [p for key, p in known.items() if models.split(key)[0] == provider] or list(known.values())
    rates = [*mine, *(p.long.rates for p in mine if p.long)]
    return Price(
        max(p.input for p in rates),
        max(p.output for p in rates),
        max(p.cache_read for p in rates),
        max(p.cache_write for p in rates),
    )


def cost_micros(price: Price | None, tokens: Tokens) -> int:
    """The cost in micro-dollars, rounded half up once for the whole call (never per kind of token)."""
    if price is None:
        return 0
    rates = price.long.rates if price.long and tokens.prompt > price.long.above else price
    total = (
        tokens.input * rates.input
        + tokens.output * rates.output
        + tokens.cache_read * rates.cache_read
        + tokens.cache_write * rates.cache_write
    )
    return (total + PER // 2) // PER


def unpriced() -> list[str]:
    """Models with no price: those in the catalogue and those the ledger has calls for."""
    with session_scope() as db:
        used = {f"{p}:{m}" for p, m in db.execute(select(UsageEvent.provider, UsageEvent.model).distinct())}
        overridden = set(db.scalars(select(ModelPrice.model)))
    keys = used | {m.key for m in models.catalogue()}
    return sorted(k for k in keys if k not in overridden and k not in models.PRICES)
