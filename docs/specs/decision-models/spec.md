# Decision models

Decision models (Kado Decisions, TypeSafe Jev, Microsoft-Decision-1.1, OpenRouter's decision models) don't write
text: they answer typed questions about a `state` with calibrated probabilities. `noul` is yes/no (a probability
from 0 to 1), `choice` picks one of named options, `score` rates on an ordered scale. They are fast and cheap,
so the agent can use them to classify, route, triage or grade instead of guessing.

## User story

As someone who uses AI Chatbot Framework for their daily work, I want my agent to ask a decision model when it
has to sort, route or judge something, so that those calls are consistent and come with a probability I can
trust, using the Kado key I already set up.

## Design

- One tool, `decide`, on the built-in `system` MCP server (`acf/system_mcp.py`). The agent reaches it like any
  connected app (`.acf/mcp/system/decide.json` + `mcp_call`). It runs in the API process, so a key never
  enters the sandbox. No new built-in agent tool.
- `acf/decisions.py`: one table of providers (path, auth header, default address, extra fields) and one
  `decide()` that sends `{model, state, questions, assets}` and checks the `answers`. All four speak the same
  body and answer shape; only these differ:

  | Provider | Address (default) | Path | Auth |
  |---|---|---|---|
  | `kado` | `https://api.kado.so/v1` | `/decisions` | Bearer; `safety_identifier` (the chat model's per-user id) |
  | `openrouter` | `https://openrouter.ai/api/v1` | `/decisions` | Bearer; `user` (the same pseudonymous id) |
  | `typesafe` | `https://api.typesafe.ai` | `/v1/systemone` | Bearer; `TypeSafe-Danger-Zone-Images: true` with images |
  | `azure` | none: the Foundry resource endpoint | `/providers/microsoft/v1/systemone` | `api-key` header |

- Keys and addresses are the provider connections users already have (Settings › Models), resolved with
  `LLMConfig.for_user`: the user's own key, or the server's key when the provider and address are the server's
  (so `ACF_LLM_PROVIDER=kado` gives every user Kado Decisions). `openrouter`, `typesafe` and `azure` are
  decision-only providers: their models are decision models, and none of them can be a chat model.
- Decision models are entries in the models list with `kind: "decision"` (`kado:kado-decisions` is built in;
  `ACF_MODELS_FILE` entries may set `"kind": "decision"`; models added under a decision-only provider are
  decision models). They are switched on and off in Settings like chat models, are never offered in the chat
  model picker, the default model, a task's model or a sub-agent's model.
- Which one answers: the tool's `model` argument (one of the user's decision models that is on), else
  `ACF_DECISION_MODEL` when it is on for the user, else the first of the user's decision models that is on and
  has a key. With none, the tool is not listed at all.
- Every call is a `usage_events` row (source `decision`), priced like other models (Kado Decisions is free);
  a billed call is refused once the user's budget is used up.
- A user's own address is reached through `acf.netguard` (public addresses only, pinned).
- Errors are one sentence for the agent; a provider's response body is never passed on. No fallback to the
  chat model.

## Acceptance criteria

- [x] With a Kado key (the user's or the server's), the agent sees `system: decide` and gets back each
      question's answer (noul / choice + confidence + probabilities / score + legend).
- [x] The Kado key, address and per-user `safety_identifier` of the chat connection are reused; the server key
      never goes to another provider or address.
- [x] OpenRouter, TypeSafe and Azure Foundry are called at their own path with their own auth.
- [x] The `model` argument picks another of the user's decision models; an unknown or switched-off one is an
      error that lists the ones that are on.
- [x] Decision models show in Settings with a "Decision model" label and an on/off switch, and are never
      offered as a chat, default, task or sub-agent model.
- [x] Images in the workspace can be sent with the question (`images`, workspace paths, png/jpeg, up to 8).
- [x] Each call writes one usage row (source `decision`); a billed call is refused when the budget is used up.
- [x] The agent uses `decide` to sort, route and rate with a stated confidence, answers from its numbers, and
      leaves it alone for writing.
- [x] Empty state: without any decision model that has a key, `decide` is not listed (nor its prompt line).
- [x] Error state: a refused key (401/403), a rate limit (429), an unknown model (404), a provider that is down
      or a malformed answer each give the agent one plain sentence, never the provider's response body.
- [x] A user's own provider address on a private network is refused (netguard).
- [x] Works at 390px wide, in light and dark.

## Out of scope

- Harness-internal uses (a gate before risky tool calls, routing a turn to a model tier): phase 2, each with
  evals of its own.
- Azure sign-in with Entra ID tokens (only the `api-key` header).
- Server-paid decisions on a provider other than the server's own (the server key only goes to its provider).
- Question types beyond `noul`, `choice` and `score` (TypeSafe's `box`, OpenRouter's extract types).

## Evidence

| Criterion | Proven by |
|---|---|
| Kado answers, tool listed | `tests/test_decisions.py::test_decide_reuses_the_kado_key_address_and_safety_identifier`, `frontend/e2e/decisions.spec.ts` › "the agent asks a decision model…" (`12e-agent-decides.png`) |
| Key / address / safety_identifier reuse; server key stays | `test_decide_reuses_the_kado_key_address_and_safety_identifier`, `test_the_servers_kado_key_answers_for_everyone` |
| Per-provider path and auth | `test_each_provider_is_called_at_its_own_path_with_its_own_auth[kado,openrouter,typesafe,azure]`, `test_azure_needs_its_resource_address` |
| `model` argument | `test_the_model_argument_picks_another_decision_model`, `test_the_default_decision_model_comes_from_settings`, e2e (OpenRouter call) |
| Settings label, never a chat model | `test_decision_models_are_never_chat_models`, `test_decision_models_from_the_models_file`, e2e (`12d-settings-decision-models.png`) |
| Images | `test_images_from_the_workspace_are_sent_as_assets` |
| Usage row, budget | `test_decide_reuses_…` (row), `test_the_servers_kado_key_answers_for_everyone` (billed, $0), `test_a_billed_decision_stops_when_the_budget_is_used` |
| Agent behaviour | `backend/evals/decisions` with the real model and judge: 3/3 (route-tickets, is-it-urgent, not-for-writing) |
| Empty state | `test_decide_is_not_listed_without_a_decision_model` |
| Error state | `test_errors_are_one_plain_sentence_without_the_providers_body[…]`, `test_unreachable_provider_and_bad_questions`, e2e (429) |
| netguard | `test_a_private_own_address_is_refused` |
| 390px, light and dark | e2e › "decision models read well on a phone, in light" (`12f-phone-light-decision-model.png`); dark at desktop in `12d`/`12e` |
