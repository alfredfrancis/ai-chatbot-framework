"""Model access through LangChain's `init_chat_model`.

Any LangChain chat provider works (`anthropic`, `openai`, `ollama`, `google_genai`, `bedrock`… — the
matching `langchain-<provider>` package must be installed). `openai` with a base URL covers every
OpenAI-compatible server (Ollama, OpenRouter, vLLM, LiteLLM).
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass, replace
from typing import Any

from langchain.chat_models import init_chat_model
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage, SystemMessage
from opentelemetry.trace import SpanKind

from acf import config, models, netguard, telemetry, usage
from acf.prices import Tokens

# What "fast" means for a sub-agent, per provider (ACF_SUBAGENT_FAST_MODEL overrides it).
FAST_MODELS = {"anthropic": "claude-haiku-5-5", "openai": "gpt-4.1-mini", "xai": "grok-4.3"}
KADO_BASE_URL = "https://api.kado.so/v1"
XAI_BASE_URL = "https://api.x.ai/v1"
# Providers reached through LangChain's OpenAI client at their OpenAI-compatible address.
OPENAI_COMPATIBLE = {"kado": KADO_BASE_URL, "xai": XAI_BASE_URL}


# Sent instead of a key when the user has none for their own provider or server.
NO_KEY = "not-set"


class LLMError(RuntimeError):
    pass


def _safety_identifier(user: Any) -> str:
    """Stable, pseudonymous per-user identifier for providers that enforce per-user limits (Kado)."""
    uid = getattr(user, "id", None)
    if uid is None:
        return ""
    s = config.settings
    key = (s.secret_key or s.public_url or "acf").encode()
    digest = hmac.new(key, f"kado:{uid}".encode(), hashlib.sha256).hexdigest()[:24]
    return f"usr_{digest}"


@dataclass
class LLMConfig:
    provider: str
    model: str
    api_key: str
    base_url: str
    effort: str = ""  # "" = the provider's own default
    context_window: int = 0  # the token window for the context meter and compaction (0 = the model's own)
    # Whom the calls are for, in the spending ledger (acf.usage): the user, and the chat or task they run in.
    user_id: int | None = None
    chat_id: int | None = None
    task_id: int | None = None
    billed: bool = True  # the server's key pays; False when the user's own key does
    safety_identifier: str = ""  # opaque per-user id for providers that expect one (e.g. Kado)
    own_address: bool = False  # base_url is the user's, so it may only reach public addresses (acf.netguard)

    @property
    def key(self) -> str:
        return f"{self.provider}:{self.model}"

    @classmethod
    def for_user(cls, user: Any, model: str = "", effort: str = "") -> LLMConfig:
        """Settings for a model key ("provider:model"; "" = the user's default) and effort ("" = the user's,
        else the model's default).

        The key and address come from the user's settings for that provider. The server's API key is only ever
        sent to the server's own provider and address. For any other provider or server the user must bring a
        key; without one a placeholder is sent, so provider libraries can't pick up the server's key from the
        environment either.
        """
        s = config.settings
        key = model or models.user_default(user)
        provider, model_id = models.split(key)
        conn = models.in_use(user).get(provider, {})
        own_key, own_url = conn.get("api_key", ""), conn.get("base_url", "")
        server_address = models.uses_server_key(provider, own_url)
        if server_address:  # empty server key: the provider library's own credentials
            api_key, base_url = own_key or s.llm_api_key, s.llm_base_url
        else:
            api_key, base_url = own_key or NO_KEY, own_url
        return cls(
            provider=provider,
            model=model_id or models.DEFAULT_MODELS.get(provider, ""),
            api_key=api_key,
            base_url=base_url,
            effort=models.resolve_effort(key, effort or user.llm_effort or ""),
            context_window=models.window_for(user, key),
            user_id=user.id,
            billed=server_address and not own_key,
            safety_identifier=_safety_identifier(user) if provider in ("kado", "openrouter") else "",
            own_address=bool(base_url) and not server_address,
        )

    @classmethod
    def for_chat(cls, user: Any, chat_id: int | None) -> LLMConfig:
        """Settings for a chat: its own model and effort, else the user's. Its calls count for the chat, and
        for its task when it is a run of one."""
        from acf.db import Chat, session_scope

        model = effort = ""
        task_id = None
        if chat_id is not None:
            with session_scope() as db:
                chat = db.get(Chat, chat_id)
                if chat is not None:
                    model, effort, task_id = chat.model, chat.effort, chat.task_id
        return replace(cls.for_user(user, model, effort), chat_id=chat_id, task_id=task_id)

    def with_model(self, choice: str, user: Any = None) -> LLMConfig:
        """These settings for a sub-agent: "inherit" (or nothing) keeps the model, "fast" is the provider's
        small model, anything else is the id of one of the user's models that is on. The provider, address
        and key never change, so a model the main agent names can't send the key anywhere else. Raises
        LLMError for any other model: the main agent picks it, so it must not run, and bill, an arbitrary id."""
        choice = (choice or "inherit").strip()
        if choice in ("inherit", self.model):
            return self
        if choice == "fast":
            choice = config.settings.subagent_fast_model or FAST_MODELS.get(self.provider) or self.model
        else:
            on = (
                [
                    m["id"]
                    for m in models.user_models(user)
                    if m["enabled"] and m["provider"] == self.provider and m["kind"] == "chat"
                ]
                if user is not None
                else []
            )
            if choice not in on:
                raise LLMError(
                    f'The model \'{choice}\' is not one of the user\'s models. Use "inherit", "fast" or one of: '
                    + ", ".join(on)
                )
        key = f"{self.provider}:{choice}"
        return replace(
            self,
            model=choice,
            effort=models.resolve_effort(key, self.effort),
            context_window=models.info(key).context_window,
        )


def make_model(cfg: LLMConfig) -> BaseChatModel:
    if not config.settings.provider_allowed(cfg.provider):
        raise LLMError(f"The provider '{cfg.provider}' is not available on this server. Choose another in Settings.")
    if not cfg.model:
        raise LLMError(f"No model set for provider '{cfg.provider}'. Choose one in Settings.")
    if not models.allowed(cfg.provider, cfg.model):
        raise LLMError(f"The model '{cfg.model}' is not available on this server. Choose another in Settings.")
    if models.is_decision(cfg.key):
        raise LLMError(f"'{cfg.model}' is a decision model: it answers questions, it can't chat. Choose another.")
    kwargs: dict[str, Any] = {"max_retries": 2}
    if cfg.api_key:
        kwargs["api_key"] = cfg.api_key
    if cfg.base_url:
        kwargs["base_url"] = cfg.base_url
    if cfg.provider == "anthropic":
        kwargs["max_tokens"] = 16000
        kwargs["default_request_timeout"] = 600
        if cfg.effort:
            kwargs["output_config"] = {"effort": cfg.effort}
    elif cfg.provider == "openai":
        kwargs["timeout"] = 600
        if config.settings.llm_stream_usage:  # token counts at the end of a stream (LangChain asks only OpenAI)
            kwargs["stream_usage"] = True
        if cfg.effort:
            kwargs["reasoning_effort"] = cfg.effort
    elif cfg.provider == "kado":
        kwargs["base_url"] = cfg.base_url or KADO_BASE_URL
        kwargs["timeout"] = 600
        kwargs["stream_usage"] = True
        if cfg.safety_identifier:
            kwargs["extra_body"] = {"safety_identifier": cfg.safety_identifier}
    elif cfg.provider == "xai":  # Grok, through xAI's OpenAI-compatible Chat Completions API
        kwargs["base_url"] = cfg.base_url or XAI_BASE_URL
        kwargs["timeout"] = 600
        kwargs["stream_usage"] = True
        if cfg.effort:
            kwargs["reasoning_effort"] = cfg.effort
    provider = "openai" if cfg.provider in OPENAI_COMPATIBLE else cfg.provider
    try:
        return init_chat_model(cfg.model, model_provider=provider, **kwargs)
    except ImportError as e:
        raise LLMError(f"Provider '{cfg.provider}' is not installed: {e}") from e
    except Exception as e:  # noqa: BLE001 - bad provider names, missing keys…
        raise LLMError(f"Could not set up the model: {e}") from e


def system_message(provider: str, *parts: str) -> SystemMessage:
    """System prompt as a plain string for OpenAI-compatible providers like Kado and xAI (xAI caches the
    prompt prefix by itself), or with cache_control blocks where providers support it."""
    if provider in OPENAI_COMPATIBLE:
        return SystemMessage(content="".join(parts))
    blocks: list[dict[str, Any]] = [{"type": "text", "text": parts[0], "cache_control": {"type": "ephemeral"}}]
    blocks.extend({"type": "text", "text": p} for p in parts[1:] if p)
    return SystemMessage(content=blocks)


class ModelCall:
    """One model call inside `traced`. Pass its answer through it (`done(ai)`); a stream passes each chunk
    to `add`, so a call stopped midway still has what came so far."""

    def __init__(self) -> None:
        self.answer: AIMessage | None = None
        self.partial: AIMessageChunk | None = None

    def __call__(self, ai: AIMessage) -> AIMessage:
        self.answer = ai
        return ai

    def add(self, chunk: AIMessageChunk) -> AIMessageChunk:
        self.partial = chunk if self.partial is None else self.partial + chunk
        return self.partial


@contextlib.asynccontextmanager
async def traced(cfg: LLMConfig, purpose: usage.Purpose, messages: list[BaseMessage]) -> AsyncIterator[ModelCall]:
    """An `acf.llm` span around one model call, and its row in the spending ledger (acf.usage):
    `async with traced(cfg, "title", messages) as done: ai = done(await model.ainvoke(messages))`.

    The row is written when the call ends: answered, cancelled (stopped, or restarted by steering), or failed
    after the answer began. Tokens the provider didn't report are estimated from `messages` and what came
    back. A call that failed before any answer (the provider refused it) records nothing.

    A model server address the user set is checked first (acf.netguard): the provider library connects from this
    process, so it may only reach public addresses."""
    if cfg.own_address and cfg.base_url:
        try:
            await netguard.check_url_async(cfg.base_url)
        except netguard.AddressError as e:
            raise LLMError(f"Your model server address can't be used: {e}") from None
    attrs = {
        "gen_ai.operation.name": "chat",
        "gen_ai.provider.name": cfg.provider,
        "gen_ai.request.model": cfg.model,
        "acf.llm.purpose": purpose,
    }
    call = ModelCall()
    cancelled = False
    with telemetry.span("acf.llm", attrs, kind=SpanKind.CLIENT) as span:
        try:
            yield call
        except asyncio.CancelledError:
            cancelled = True
            raise
        finally:
            got = call.answer if call.answer is not None else call.partial
            if got is not None or cancelled:
                meta = got.usage_metadata if got is not None else None
                telemetry.llm_usage(span, cfg.provider, meta)
                tokens = usage.reported(meta)
                estimated = tokens is None
                if tokens is None:
                    out = estimate_tokens(got.content) + estimate_tokens(got.tool_calls or "") if got else 0
                    tokens = Tokens(input=_estimate_input(messages), output=out)
                await usage.record(cfg, purpose, tokens, estimated)


def friendly_error(e: BaseException) -> str:
    """Turn provider exceptions into one sentence a non-technical user understands."""
    name = type(e).__name__
    status = getattr(e, "status_code", None) or getattr(getattr(e, "response", None), "status_code", None)
    msg = str(e)
    if status == 401 or name == "AuthenticationError":
        return "The model's API key is missing or invalid. Add one in Settings."
    if status == 429 or name == "RateLimitError":
        return "The model is rate limited right now. Try again in a minute."
    if name in ("APIConnectionError", "ConnectError", "ConnectionError") or "Connection error" in msg:
        return "Could not reach the model. Check the server address in Settings."
    if status:
        return f"Model error ({status}): {msg[:300]}"
    return f"Model error: {msg[:300]}"


def text_of(ai: AIMessage) -> str:
    """The visible text of a model answer (no thinking, no tool calls)."""
    if isinstance(ai.content, str):
        return ai.content.strip()
    return "\n".join(b.get("text", "") for b in ai.content if isinstance(b, dict) and b.get("type") == "text").strip()


def calls_of(ai: AIMessage) -> list[dict[str, Any]]:
    """The tool calls of a model answer; one with arguments that didn't parse carries an `error` saying where
    the JSON broke and what the model sent, so it can send the call again."""
    return list(ai.tool_calls) + [
        {
            "id": c.get("id") or f"invalid_{i}",
            "name": c.get("name") or "unknown",
            "args": {},
            "error": _json_error(c.get("args")) or c.get("error") or "the arguments are not valid JSON",
        }
        for i, c in enumerate(ai.invalid_tool_calls)
    ]


def _json_error(raw: str | None) -> str:
    """Why `raw` is not a JSON object, and what it was (cut to fit), for the model."""
    if not raw:
        return ""
    try:
        json.loads(raw)
        why = "they are not a JSON object"
    except json.JSONDecodeError as e:
        why = f"{e.msg} at line {e.lineno} column {e.colno}"
    sent = raw if len(raw) <= 1_000 else f"{raw[:1_000]}… ({len(raw)} characters)"
    return f"{why}. You sent: {sent}"


def estimate_tokens(obj: Any) -> int:
    """Cheap token estimate (~4 characters per token)."""
    return len(str(obj)) // 4


def _estimate_input(messages: list[BaseMessage]) -> int:
    return sum(estimate_tokens(m.content) + estimate_tokens(getattr(m, "tool_calls", None) or "") for m in messages)
