"""Decision models: typed questions about a state, answered with calibrated probabilities instead of text.

Kado Decisions, OpenRouter's decision models (Jev, Microsoft-Decision, …), TypeSafe's Jev and Microsoft-Decision on
Azure AI Foundry share one request and one answer:

    {"model": …, "state": <text or JSON>, "questions": {name: {"type": "noul" | "choice" | "score", …}},
     "assets": {name: {"type": "image", "format": "png", "data_base64": …}}}
    -> {"answers": {name: {"type": …, "noul" | "choice" | "score": …, "confidence", "probabilities", "legend"}},
        "usage": {"input_tokens": …, "output_tokens": …}}

so a provider is a row of PROVIDERS: its path, how it takes the key, and its default address. Keys and addresses
are the user's provider connections (LLMConfig.for_user), so the server's key only goes to the server's own
provider and address, and Kado gets the same per-user safety_identifier as its chat model.

LangChain has no decision-model API, so this module calls the providers over HTTP itself (AGENTS.md rule 4 covers
chat models). A user's own address goes through acf.netguard. The agent reaches all this through the `decide` tool
of the built-in system MCP server (acf.system_mcp), never from the sandbox, so keys stay in this process.
"""

from __future__ import annotations

import base64
import contextlib
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

import httpx
from opentelemetry.trace import SpanKind

from acf import budget, config, models, netguard, telemetry, usage, workspace
from acf.llm import KADO_BASE_URL, NO_KEY, LLMConfig, estimate_tokens
from acf.prices import Tokens

TIMEOUT = 60
MAX_IMAGES = 8
MAX_IMAGE_BYTES = 3 * 1024 * 1024  # providers take up to 4 MiB a request
IMAGE_FORMATS = {".png": "png", ".jpg": "jpeg", ".jpeg": "jpeg"}
_ANSWER_FIELDS = ("type", "noul", "choice", "score", "confidence", "probabilities", "legend")


class DecisionError(Exception):
    """A decision that couldn't be made; the message is one sentence for the agent (and the person reading)."""


@dataclass(frozen=True)
class Provider:
    base_url: str  # "" = none: the user gives the address (Azure: their Foundry resource)
    path: str
    key_header: str = "authorization"  # "authorization" sends "Bearer <key>"; any other header gets the key as is
    id_field: str = ""  # the body field for the user's pseudonymous id (LLMConfig.safety_identifier)
    image_headers: dict[str, str] = field(default_factory=dict)  # sent with requests that carry images


PROVIDERS = {
    "kado": Provider(KADO_BASE_URL, "/decisions", id_field="safety_identifier"),
    "openrouter": Provider("https://openrouter.ai/api/v1", "/decisions", id_field="user"),
    "typesafe": Provider(
        "https://api.typesafe.ai", "/v1/systemone", image_headers={"TypeSafe-Danger-Zone-Images": "true"}
    ),
    "azure": Provider("", "/providers/microsoft/v1/systemone", key_header="api-key"),
}


def _name(provider: str) -> str:
    return models.PROVIDER_NAMES.get(provider, provider)


# ------------------------------------------------------------------ which model


def available(user: Any) -> list[str]:
    """The user's decision models that are on and have a key, of providers ACF can call."""
    return [
        m["key"]
        for m in models.user_models(user)
        if m["kind"] == "decision" and m["enabled"] and m["has_key"] and m["provider"] in PROVIDERS
    ]


def pick(user: Any, model: str = "") -> str:
    """The decision model to ask: `model` when it is one of the user's that is on, else ACF_DECISION_MODEL when
    it is, else the first that is."""
    on = available(user)
    if model:
        if model not in on:
            listed = ", ".join(on) or "none (add a key for one in Settings › Models)"
            raise DecisionError(f"'{model}' is not one of your decision models that is on. Use one of: {listed}")
        return model
    if config.settings.decision_model in on:
        return config.settings.decision_model
    if not on:
        raise DecisionError("No decision model is set up. Add a key for one in Settings › Models.")
    return on[0]


# ------------------------------------------------------------------ what is asked


def check_questions(questions: Any) -> None:
    """Refuse malformed questions before anything is sent, with a message the agent can act on."""
    if not isinstance(questions, dict) or not questions:
        raise DecisionError("Ask at least one question: {name: {type, instructions, criteria}}.")
    for name, q in questions.items():
        if not isinstance(q, dict) or not isinstance(q.get("type"), str):
            raise DecisionError(f"Question '{name}' needs a type: noul, choice or score.")
        if q["type"] in ("noul", "choice", "score") and not str(q.get("instructions") or "").strip():
            raise DecisionError(f"Question '{name}' needs instructions: the question itself.")
        criteria = q.get("criteria")
        if q["type"] == "choice" and (not isinstance(criteria, dict) or len(criteria) < 2):
            raise DecisionError(
                f"Choice question '{name}' needs at least two options in criteria: {{name: description}}."
            )
        if q["type"] == "score" and (not isinstance(criteria, list) or len(criteria) < 2):
            raise DecisionError(f"Score question '{name}' needs criteria as an ordered list of levels, lowest first.")


def images(user_id: int, paths: list[str]) -> dict[str, dict[str, str]]:
    """Workspace images as assets, each named by its file name (the state refers to it as image:<name>)."""
    if len(paths) > MAX_IMAGES:
        raise DecisionError(f"Send at most {MAX_IMAGES} images.")
    assets: dict[str, dict[str, str]] = {}
    for rel in paths:
        try:
            path = workspace.resolve(user_id, rel)
        except ValueError as e:
            raise DecisionError(str(e)) from None
        fmt = IMAGE_FORMATS.get(path.suffix.lower())
        if fmt is None:
            raise DecisionError(f"{rel}: images must be png or jpeg.")
        if not path.is_file():
            raise DecisionError(f"No file at {rel}.")
        data = path.read_bytes()
        if len(data) > MAX_IMAGE_BYTES:
            raise DecisionError(f"{rel} is too large: images may be at most 3 MB.")
        assets[path.name] = {"type": "image", "format": fmt, "data_base64": base64.b64encode(data).decode()}
    return assets


# ------------------------------------------------------------------ asking


def _refused(provider: str, model: str, status: int) -> DecisionError:
    """One sentence for a refusal. The provider's body is never passed on: it reaches the person reading the chat."""
    name = _name(provider)
    if status in (401, 403):
        return DecisionError(
            f"{name}'s key was refused, or it can't use decision models. Check the key in Settings › Models."
        )
    if status == 404:
        return DecisionError(f"{name} doesn't know the model '{model}'.")
    if status == 413:
        return DecisionError(f"{name} refused a request that large: send smaller or fewer images.")
    if status == 429:
        return DecisionError(f"{name} is rate limited right now. Try again in a minute.")
    if status in (400, 422):
        return DecisionError(f"{name} refused the questions. Check each one's type, instructions and criteria.")
    return DecisionError(f"{name} answered with an error ({status}). Try again later.")


def _answers(data: Any, questions: dict[str, Any]) -> dict[str, dict[str, Any]]:
    answers = data.get("answers") if isinstance(data, dict) else None
    if not isinstance(answers, dict) or not all(isinstance(answers.get(q), dict) for q in questions):
        raise DecisionError("The decision model didn't answer the questions. Try again.")
    return {q: {k: answers[q][k] for k in _ANSWER_FIELDS if k in answers[q]} for q in questions}


def _tokens(data: dict[str, Any], body: dict[str, Any]) -> tuple[Tokens, bool]:
    reported = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    try:
        tokens = Tokens(input=int(reported["input_tokens"]), output=int(reported.get("output_tokens") or 0))
        return tokens, False
    except (KeyError, TypeError, ValueError):
        return Tokens(input=estimate_tokens(body), output=len(body["questions"])), True


@contextlib.asynccontextmanager
async def _client(cfg: LLMConfig) -> AsyncIterator[httpx.AsyncClient]:
    """The operator's addresses are trusted; a user's own goes through netguard (public addresses only, pinned)."""
    if cfg.own_address:
        async with netguard.client(timeout=TIMEOUT) as c:
            yield c
    else:
        async with httpx.AsyncClient(timeout=TIMEOUT) as c:
            yield c


async def decide(
    cfg: LLMConfig, state: Any, questions: dict[str, Any], assets: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Ask cfg's decision model the questions about state. Returns {"model": "provider:model", "answers": …}; each
    answered call is a row in the spending ledger. Raises DecisionError."""
    check_questions(questions)
    provider = PROVIDERS.get(cfg.provider)
    name = _name(cfg.provider)
    if provider is None:
        raise DecisionError(f"{name} has no decision models ACF can use.")
    base = (cfg.base_url or provider.base_url).rstrip("/")
    if not base:
        raise DecisionError(f"{name} needs its server address: add it with the key in Settings › Models.")
    if not cfg.api_key or cfg.api_key == NO_KEY:
        raise DecisionError(f"{name} needs an API key: add one in Settings › Models.")
    if stopped := budget.stops(cfg):
        raise DecisionError(stopped.message())

    body: dict[str, Any] = {"model": cfg.model, "state": state, "questions": questions}
    headers = {provider.key_header: f"Bearer {cfg.api_key}" if provider.key_header == "authorization" else cfg.api_key}
    if assets:
        body["assets"] = assets
        headers.update(provider.image_headers)
    if provider.id_field and cfg.safety_identifier:
        body[provider.id_field] = cfg.safety_identifier

    attrs = {
        "gen_ai.operation.name": "decision",
        "gen_ai.provider.name": cfg.provider,
        "gen_ai.request.model": cfg.model,
        "acf.llm.purpose": "decision",
    }
    with telemetry.span("acf.llm", attrs, kind=SpanKind.CLIENT):
        try:
            async with _client(cfg) as client:
                r = await client.post(base + provider.path, json=body, headers=headers)
        except netguard.AddressError as e:
            raise DecisionError(f"Your {name} server address can't be used: {e}") from None
        except httpx.HTTPError:
            raise DecisionError(f"Could not reach {name}. Check its server address in Settings › Models.") from None
        if r.status_code >= 400:
            raise _refused(cfg.provider, cfg.model, r.status_code)
        try:
            data = r.json()
        except ValueError:
            data = None
        answers = _answers(data, questions)
        tokens, estimated = _tokens(data, body)
        await usage.record(cfg, "decision", tokens, estimated)
    return {"model": cfg.key, "answers": answers}
