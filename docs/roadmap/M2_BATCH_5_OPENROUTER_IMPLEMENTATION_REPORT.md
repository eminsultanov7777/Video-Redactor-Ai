# M2 Batch 5 (Part 2) Implementation Report — OpenRouter Adapter

**Starting SHA:** `02f6c8308492e807bfbb6e852ba1ef35efd1a03a`
**Branch:** `feature/m2-ai-provider-gateway`
**Final SHA:** reported in the delivery response (a commit cannot embed its own object ID)
**Scope:** OpenRouter only. Batch 6 not started. No agents, frontend, streaming, embeddings, multimodal,
failover, new queue or cloud infrastructure.

## 1. What was built

| File | Purpose |
|---|---|
| `backend/app/ai/adapters/openrouter.py` | `OpenRouterAdapter`, implementing the existing `ProviderAdapter` protocol |
| `backend/app/ai/catalog.py` | `OPENROUTER_MODELS` (two verified entries) and an informational `pricing_tier` field (`free` / `paid` / `None`); no prices |
| `backend/app/ai/service.py` | `default_adapters()` now registers Gemini **and** OpenRouter. The API and worker already use it; `create_ai_runtime(adapters=None)` still registers none |
| `backend/tests/ai/test_openrouter_adapter.py` | 98 mocked-HTTP contract tests, including gateway and ledger integration |
| `backend/tests/ai/test_gemini_adapter.py` | Registry assertion updated from "Gemini only" to Gemini + OpenRouter |
| `docs/roadmap/M2_AI_PROVIDER_GATEWAY_SPEC.md` | OpenRouter status note |

Reused unchanged: the contracts, `ModelGateway` (`SQLAlchemyModelGateway`), `ProviderManager`,
`SecretStore`, `UsageLedger`, pricing, the M1 `JobRunner`, and the shared API/worker runtime. There is
still one gateway, one ledger and one job runner. No dependency changed: `httpx` was already a runtime
dependency after part 1.

## 2. Official documentation used (read 2026-11-20; documentation and website pages only, no API endpoint was called)

- API overview — https://openrouter.ai/docs/api-reference/overview
- Chat completion — https://openrouter.ai/docs/api-reference/chat-completion
- Authentication — https://openrouter.ai/docs/api-reference/authentication
- Errors — https://openrouter.ai/docs/api-reference/errors
- Limits (also documents `GET /api/v1/key` and free-model rate limits) — https://openrouter.ai/docs/api-reference/limits
- Usage accounting — https://openrouter.ai/docs/use-cases/usage-accounting
- Provider routing — https://openrouter.ai/docs/features/provider-routing
- Model fallbacks — https://openrouter.ai/docs/guides/routing/model-fallbacks.md
- Free variant — https://openrouter.ai/docs/guides/routing/model-variants/free.md
- Model routing (Auto Router) — https://openrouter.ai/docs/features/model-routing
- FAQ — https://openrouter.ai/docs/faq
- Model pages — https://openrouter.ai/collections/free-models, https://openrouter.ai/nvidia/nemotron-3-ultra-550b-a55b:free,
  https://openrouter.ai/openai/gpt-4o-mini, https://openrouter.ai/openrouter/free

| Item | Implementation | Documented basis |
|---|---|---|
| Endpoint | `POST https://openrouter.ai/api/v1/chat/completions` (fixed) | Production server `https://openrouter.ai/api/v1` |
| Auth | `Authorization: Bearer <key>` only | Authentication page |
| Attribution headers | Not sent | `HTTP-Referer`, `X-OpenRouter-Title`/`X-Title` and categories are optional |
| Request | `model`, `messages[{role, content}]`, `stream:false`, `max_completion_tokens` (when set; `max_tokens` is deprecated), `temperature` (when set), `provider:{allow_fallbacks:false, require_parameters:true, data_collection:"deny", zdr:true}` (privacy fields added in §9) | Chat completion and provider-routing pages |
| Response | `id` → provider request ID; `model`; `choices[0].message.content`; `choices[0].finish_reason` | ChatResult schema; normalized finish reasons are `stop`, `length`, `content_filter`, `tool_calls`, `error` |
| Usage | `prompt_tokens` → input, `completion_tokens` → output, `prompt_tokens_details.cached_tokens` → cached input | Always returned for non-streaming. `usage.include` is deprecated and has no effect |
| Errors | HTTP status classification; `{"error": {...}}` in a 200 body and `choices[].error` detected | Errors page: a 200 can carry an error |
| Connectivity | `GET https://openrouter.ai/api/v1/key` | Limits page (key metadata) |

## 3. Verified model IDs (curated catalog)

| App model ID = native slug | Tier | Verification | Limits |
|---|---|---|---|
| `nvidia/nemotron-3-ultra-550b-a55b:free` | **free** (as listed) | Free-models collection, "Model rankings updated November 2026", shows $0 input / $0 output and "supports text input and output"; model page exists | Context listed only as "1M" and max output not stated, so both stay `null` |
| `openai/gpt-4o-mini` | **paid** | Model page exists with pay-as-you-go pricing (no numbers recorded) | Not stated, so `null` |

- **Free is not permanent.** It reflects the listing on 2026-11-20. OpenRouter documents that free
  variants "may have different rate limits or availability", with free-model limits of 20 requests/min
  and 50/day (1,000/day after $10 of purchased credits). The adapter never assumes a model is free; the
  `pricing_tier` is informational.
- **Excluded:**
  - `openrouter/auto` and `openrouter/free`: routers that pick the model themselves. The adapter refuses
    any `openrouter/*` slug.
  - Multimodal free models (e.g. `google/gemma-4-26b-a4b-it:free`).
  - `meta-llama/llama-3.3-70b-instruct:free` and `deepseek/deepseek-chat-v3-0324:free`: their pages
    return 404.
  - `google/gemini-2.5-flash`: Google retires it upstream.
- The catalog is not written to SQLite and does not change any default (Batch 6 configuration).

## 4. Security decisions

- **Fixed host and validated slugs.** The host is always `openrouter.ai` over HTTPS; no EU/US regional
  host and no configurable URL. The slug must match `vendor/model[:variant]` in lowercase, which refuses
  URLs, queries, `..`, extra path segments, `~` aliases and `openrouter/*` routers before any request.
  A model belonging to another provider is refused.
- **No silent switching.**
  - OpenRouter otherwise falls back to other upstream providers by default (`allow_fallbacks` defaults
    to `true`), and a `models` list can make a different model answer. Every request sets
    `allow_fallbacks:false` and never sends `models` or `route`.
  - OpenRouter silently ignores unsupported parameters, so `require_parameters:true` makes such a
    request fail instead.
  - A response whose `model` is not the requested slug is rejected. Accepted forms are: the requested
    slug, the same model without its `:free` variant, or that model with a version suffix such as
    `openai/gpt-4o-mini-2024-07-18`.
- **Credential handling.** The key is used only in the `Authorization` header, after a
  printable-ASCII check. It is never placed in the URL and never logged. The adapter's repr is
  `OpenRouterAdapter()`. Error bodies are drained under a size cap but never parsed for text.
- **One attempt.**
  - `follow_redirects=False`: a 3xx is `response_invalid`, and only one request is ever made.
  - No retries; `trust_env=False`; TLS verification on.
  - An overall deadline plus a connect limit of ≤ 10 s.
  - The response body is streamed with a 4 MiB cap; error bodies are capped at 64 KiB.
- **Error categories.**

  | Response | Category |
  |---|---|
  | 401 | authentication |
  | 402 (credits), 403 (permission, guardrail or moderation) | permission |
  | 404 | configuration |
  | 408, 524 | timeout |
  | 429 | rate_limited, retryable, `Retry-After` honoured only if 0 < s ≤ 3600 |
  | 503 (no available provider), 529 (overloaded) | provider_unavailable, retryable |
  | 500, 502, other 5xx | provider_unavailable, not retryable (the outcome is ambiguous) |
  | other 4xx (400, 413, 422 …) | invalid_request |
  | connect failure | connection, retryable |
  | read timeout | timeout |
  | error object in a 200 body or in a choice | classified by its numeric `code`; otherwise unknown |
  | `finish_reason: "error"` | unknown |
  | `content_filter` without text | invalid_request |
  | malformed JSON or structure, list-typed content, invalid usage | response_invalid |

  All failures are `ProviderError` with no chained raw exception.
- **Cancellation** propagates after the HTTP stream is closed; the gateway records the attempt as
  `cancelled`.

## 5. Usage and cost handling

- **Provider-reported counts only.** `usage.prompt_tokens`, `completion_tokens` and
  `prompt_tokens_details.cached_tokens` are mapped. If none of them is present, usage is
  `unavailable`: NULL counts, never zero.
- **Cost.** OpenRouter's own `usage.cost` (credits) and `cost_details` are not used, because the
  existing `GenerationResponse` contract carries token counts only. Cost is therefore computed only by
  the gateway, from a configured price snapshot with fixed-point arithmetic. A model without a configured
  price, such as a free model, gets **NULL cost** (`cost_source = unavailable`), never an assumed zero.
- **Reasoning tokens.** The docs do not say whether `completion_tokens_details.reasoning_tokens` is
  included in `completion_tokens`. `completion_tokens` is recorded as reported, without adding reasoning
  tokens, to avoid double counting.
- **Integration test results.** The integration test confirms:
  - a paid model with a test-fixture price gets the exact configured-price cost;
  - a free model with no price gets NULL cost;
  - a 429 gives a failed row with unavailable usage;
  - no key, prompt or completion appears in any ledger row.

## 6. Tests

| Command | Result |
|---|---|
| `uv run --frozen --extra dev pytest -q -p no:cacheprovider tests/ai/test_openrouter_adapter.py tests/ai/test_gemini_adapter.py` | **185 passed** (98 OpenRouter + 87 Gemini) |
| `uv run --frozen --extra dev pytest -q -p no:cacheprovider` (full backend, run once) | **498 passed, 7 skipped**, 1 warning (Starlette/AnyIO deprecation), 101 s |

The 7 skips are: the opt-in Windows Credential Manager integration test, 5 opt-in Windows Job Object smoke
tests, and the directory-symlink test (`WinError 1314`). Frontend checks were not run because no frontend
file changed.

The OpenRouter tests cover:

- request mapping (exact URL, no query string, Bearer header, no attribution headers, exact body, no
  `models`/`route`); free-variant requests;
- finish reasons; provider-reported, missing, partial and invalid usage;
- 14 HTTP status mappings with retryability; `Retry-After` bounds; errors inside 200 bodies and choices;
  content-filter refusals;
- malformed JSON and structures; unsafe request IDs; served-model substitution;
- oversized responses (declared and streamed); 4 redirect codes; no retries on 429/502/503/529;
- transport failures; the overall deadline; cancellation closing the stream;
- unsafe or router slugs, a foreign provider, bad credentials and bad timeouts refused before any request;
- log and canary leak checks; the `GET /key` connectivity check;
- catalog free/paid without prices; the registry;
- the real transport being blocked;
- gateway and ledger integration.

## 7. Real API calls

**None.** All adapter traffic in tests goes through `httpx.MockTransport`, and the suite-wide
`no_real_network` fixture (added in part 1) makes any real `httpx` transport raise; a dedicated test proves
the real OpenRouter adapter is refused. No API key — real or test — was sent to OpenRouter. Documentation
was read from website/doc pages only; no `https://openrouter.ai/api/...` endpoint was requested.

## 8. Remaining issues

- **Provider-reported cost is not recorded.** OpenRouter returns `usage.cost`, and the ledger schema has
  a `provider_reported` cost source, but the normalized contract cannot carry it. Adding it would change
  the Batch 1/4 contract; that is a decision for later, not made here.
- **Reasoning tokens** are not confirmed to be included in `completion_tokens` (see §5).
- **Served-model check.** It accepts the slug, the slug without its `:variant`, and a version suffix. If
  OpenRouter reports models differently, valid answers are rejected visibly, never accepted silently.
- **`require_parameters:true` and `allow_fallbacks:false`** can make requests fail when no single upstream
  provider supports every parameter or is available. That is the intended trade-off for no silent changes.
- **Data collection.** Resolved by the privacy fix (§9): every request now denies data collection and
  requires Zero Data Retention.
- **`GET /api/v1/key` billing.** It is a key-metadata call that performs no generation, but its
  billability is not stated in the docs.
- **No live verification.** No live call was permitted. An opt-in, explicitly named live smoke test
  remains future work.
- **Carried over.** The Batch 6 question about ledgering a model-less connectivity test (`ai_usage.model_id`
  is NOT NULL) still applies to both adapters.

## 9. Privacy fix (after Codex review)

**Finding:** OpenRouter's `provider.data_collection` defaults to `allow`, so a request could be served by
an upstream provider that stores or trains on prompts.

**Change** (`backend/app/ai/adapters/openrouter.py` only; Gemini, gateway and ledger untouched): every
chat-completions request now sends a copy of the module constant `PROVIDER_PREFERENCES`:

```json
{"allow_fallbacks": false, "require_parameters": true, "data_collection": "deny", "zdr": true}
```

- `data_collection: "deny"` restricts routing to upstream providers that do not collect/store user data
  (documented `provider` field, values `"allow" | "deny"`).
- `zdr: true` restricts routing to Zero Data Retention endpoints (documented `provider` field).
- The existing `allow_fallbacks: false` and `require_parameters: true` are unchanged.

**Effect:** if no permitted upstream provider can serve a model (free variants in particular may rely on
providers that log or train), OpenRouter returns an error, which the adapter maps to a safe category. It
never silently falls back to a non-private provider. Free availability under these restrictions is
therefore not guaranteed.

**Tests** (`backend/tests/ai/test_openrouter_adapter.py`):
- the exact-body test now expects both fields;
- `test_privacy_restrictions_are_always_sent` covers free and paid models × four combinations of optional
  settings;
- `test_privacy_preferences_constant_cannot_drift` pins the constant.

Focused run: `uv run --frozen --extra dev pytest -q -p no:cacheprovider tests/ai/test_openrouter_adapter.py`
→ **107 passed**. All HTTP is mocked; no real API call was made.
