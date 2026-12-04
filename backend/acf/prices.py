"""What model calls cost, in integer micro-dollars (millionths of a dollar).

A model's price is the admin's (the model_prices table), else the default next to the models list
(acf.models.PRICES), else none. A billed call to a model with no price costs the highest known rates
(`fallback_price`), so nothing the server's key pays for runs free; its row is flagged `unpriced`, and the
model is listed by `unpriced()` until an admin prices it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from acf import models
from acf.db import ModelPrice, UsageEvent, User, session_scope, utcnow
from acf.models import Price

PER = 1_000_000  # prices are per million tokens
MAX_RATE = 10**12  # at most $1,000,000 per million tokens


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


def _fallback_from(known: dict[str, Price], provider: str) -> Price:
    mine = [p for key, p in known.items() if models.split(key)[0] == provider] or list(known.values())
    rates = [*mine, *(p.long.rates for p in mine if p.long)]
    return Price(
        max(p.input for p in rates),
        max(p.output for p in rates),
        max(p.cache_read for p in rates),
        max(p.cache_write for p in rates),
    )


def fallback_price(provider: str) -> Price:
    """What a billed call to a model with no price costs: the highest known rates of the provider's models
    (of all models when none of the provider's has a price), each rate taken on its own."""
    with session_scope() as db:
        known = {**models.PRICES, **{r.model: _admin_price(r) for r in db.scalars(select(ModelPrice))}}
    return _fallback_from(known, provider)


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


def _rate_dict(p: Price) -> dict[str, int]:
    return {
        "input_micros": p.input,
        "output_micros": p.output,
        "cache_read_micros": p.cache_read,
        "cache_write_micros": p.cache_write,
    }


def list_prices(db: Session) -> list[dict[str, Any]]:
    """Every known model (catalogue, built-in price list, admin overrides, and models seen in usage_events),
    with its current effective rates, default rates, and whether it is unpriced."""
    catalogue = {m.key: m for m in models.catalogue()}
    used = {f"{p}:{m}" for p, m in db.execute(select(UsageEvent.provider, UsageEvent.model).distinct())}
    overrides = {r.model: r for r in db.scalars(select(ModelPrice))}
    updater_ids = {r.updated_by for r in overrides.values() if r.updated_by is not None}
    updater_names = (
        dict(db.execute(select(User.id, User.name).where(User.id.in_(updater_ids))).all()) if updater_ids else {}
    )
    known = {**models.PRICES, **{k: _admin_price(r) for k, r in overrides.items()}}
    all_keys = sorted(set(catalogue) | set(models.PRICES) | used | set(overrides))
    out: list[dict[str, Any]] = []
    for key in all_keys:
        provider, model_id = models.split(key)
        info = catalogue.get(key)
        default_price = models.PRICES.get(key)
        override = overrides.get(key)
        effective = _admin_price(override) if override is not None else default_price
        fallback = None if effective is not None else _fallback_from(known, provider)
        out.append(
            {
                "model": key,
                "provider": provider,
                "id": model_id,
                "name": info.name if info and info.name else model_id,
                "in_catalogue": info is not None,
                "custom": override is not None,
                "unpriced": effective is None,
                "input_micros": effective.input if effective is not None else None,
                "output_micros": effective.output if effective is not None else None,
                "cache_read_micros": effective.cache_read if effective is not None else None,
                "cache_write_micros": effective.cache_write if effective is not None else None,
                "default": _rate_dict(default_price) if default_price is not None else None,
                "fallback": _rate_dict(fallback) if fallback is not None else None,
                "updated_at": override.updated_at.isoformat() + "Z" if override and override.updated_at else None,
                "updated_by": updater_names.get(override.updated_by) if override and override.updated_by else None,
            }
        )
    # Show unpriced models first so admins spot them immediately, then catalogue/alphabetical.
    out.sort(key=lambda item: (not item["unpriced"], not item["in_catalogue"], item["model"]))
    return out


def normalize_model_key(raw: str) -> str:
    key = raw.strip()
    if not key or len(key) > 200 or any(c.isspace() for c in key):
        from acf import admin

        raise admin.Refused(400, "Enter a model key as provider:model with no spaces.")
    provider, model_id = models.split(key)
    if not model_id or not models.PROVIDER_ID.fullmatch(provider):
        from acf import admin

        raise admin.Refused(400, "Enter a model key as provider:model.")
    return f"{provider}:{model_id}"


def set_price(
    db: Session,
    actor: User,
    model_key: str,
    input_micros: int,
    output_micros: int,
    cache_read_micros: int,
    cache_write_micros: int,
) -> None:
    """Create or update an admin override in model_prices under the org lock and record it in AdminEvent."""
    from acf import admin

    admin.lock(db)
    key = normalize_model_key(model_key)
    row = db.get(ModelPrice, key)
    before = _rate_dict(_admin_price(row)) if row is not None else None
    after = {
        "input_micros": input_micros,
        "output_micros": output_micros,
        "cache_read_micros": cache_read_micros,
        "cache_write_micros": cache_write_micros,
    }
    if row is None:
        db.add(
            ModelPrice(
                model=key,
                input_micros=input_micros,
                output_micros=output_micros,
                cache_read_micros=cache_read_micros,
                cache_write_micros=cache_write_micros,
                updated_at=utcnow(),
                updated_by=actor.id,
            )
        )
    else:
        if before == after:
            return
        row.input_micros = input_micros
        row.output_micros = output_micros
        row.cache_read_micros = cache_read_micros
        row.cache_write_micros = cache_write_micros
        row.updated_at = utcnow()
        row.updated_by = actor.id
    admin.record(db, actor, "price_changed", None, model=key, **{"from": before, "to": after})


def reset_price(db: Session, actor: User, model_key: str) -> None:
    """Remove an admin override in model_prices so the model reverts to its default (or unpriced)."""
    from acf import admin

    admin.lock(db)
    key = normalize_model_key(model_key)
    row = db.get(ModelPrice, key)
    if row is None:
        raise admin.Refused(404, "No custom price is set for this model.")
    before = _rate_dict(_admin_price(row))
    db.delete(row)
    admin.record(db, actor, "price_reset", None, model=key, **{"from": before})
