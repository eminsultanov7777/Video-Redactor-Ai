# M2 Batch 5 (Part 1) Implementation Report — Google Gemini Adapter

**Starting SHA:** `663718c3d25fafab182bd17ddd78fef80353608a`
**Branch:** `feature/m2-ai-provider-gateway`
**Final SHA:** reported in the delivery response (a commit cannot embed its own object ID)
**Scope:** Gemini only. OpenRouter, agents, frontend, streaming, embeddings, multimodal and failover were not started.

## 1. What was built

| File | Purpose |
|---|---|
| `backend/app/ai/adapters/gemini.py` | `GeminiAdapter`, implementing the existing `ProviderAdapter` protocol (`generate`, `test_connection`) |
| `backend/app/ai/catalog.py` | Curated Gemini model metadata (verified Stable models, limits, no prices); not written to SQLite |
| `backend/app/ai/service.py` | `default_adapters()` (Gemini only); `create_ai_runtime(adapters=None)` still registers none, as in Batch 4 |
| `backend/app/main.py`, `backend/app/worker.py` | Both pass `adapters=default_adapters()` to the same `create_ai_runtime` |
| `backend/pyproject.toml`, `backend/uv.lock` | `httpx==0.28.1` moved from the `dev` extra to runtime dependencies (same pinned version; no new package) |
| `backend/tests/conftest.py` | Autouse fixture that refuses any real network request in every test |
| `backend/tests/ai/test_gemini_adapter.py` | 87 mocked-HTTP contract tests (including the gateway/ledger end-to-end test) |
| `docs/roadmap/M2_AI_PROVIDER_GATEWAY_SPEC.md` | Batch 5 status note |

The adapter plugs into the Batch 4 path unchanged. `ProviderManager` resolves the model, the gateway
fetches the key from `SecretStore` as a `SecretStr`, `UsageLedger` writes the `started` row, the adapter
makes one attempt, and the gateway finalizes the ledger and computes cost from configured prices. No
Batch 1–4 module was restructured. The only changed line in Batch 4 code is the explicit adapter
registration in `main.py`/`worker.py`.

## 2. API contract used (official documentation)

The ai.google.dev documentation URLs now permanently redirect (301) to aistudio.google.com at the same
paths. Pages read on 2026-11-20:

- generateContent reference — https://aistudio.google.com/api-reference/generate-content and
  https://aistudio.google.com/api-reference/generate-content/generate-content
- Models API — https://aistudio.google.com/api-reference/models
- Models overview and model pages — https://aistudio.google.com/docs/models,
  `/docs/models/gemini-3.8-flash`, `/gemini-3.6-flash`, `/gemini-3.5-flash-lite`, `/gemini-3.1-flash-lite`,
  `/gemini-2.5-pro`, `/gemini-2.5-flash`, `/gemini-2.5-flash-lite`
- Thinking — https://aistudio.google.com/docs/thinking; pricing table labels — https://aistudio.google.com/docs/pricing
  (no prices were taken)
- Troubleshooting — https://aistudio.google.com/docs/troubleshooting; API errors —
  https://aistudio.google.com/docs/api-errors; API keys — https://aistudio.google.com/docs/api-key

| Item | Implementation | Source / note |
|---|---|---|
| Endpoint | `POST https://generativelanguage.googleapis.com/v1beta/models/{code}:generateContent` | generateContent reference (documents `v1beta`) |
| Auth | `x-goog-api-key` header | Documented for this host (API key page). The generateContent REST example uses `?key=`; the header was chosen deliberately so the key never appears in a URL. |
| Request | `contents[{role: user\|model, parts[{text}]}]`, `systemInstruction{parts[{text}]}`, `generationConfig{maxOutputTokens, temperature}` (only when set) | generateContent request body (camelCase) |
| Response text | `candidates[0].content.parts[].text`, excluding `thought: true` parts | Candidate / Part |
| Finish reason | `STOP`→stop; `MAX_TOKENS`, `CONTINUATION`→max_tokens; `SAFETY`, `RECITATION`, `BLOCKLIST`, `PROHIBITED_CONTENT`, `SPII`, `IMAGE_*`→safety; all others→other | FinishReason enum (23 values) |
| Request ID | `responseId`, kept only if it matches the safe ID pattern | Response `responseId` |
| Usage | `promptTokenCount`→input; `candidatesTokenCount + thoughtsTokenCount`→output; `cachedContentTokenCount`→cached input | `promptTokenCount` includes cached content. Thinking is billed as output ("Output price (including thinking tokens)"; "response pricing is the sum of output tokens and thinking tokens") and `totalTokenCount` lists thoughts separately from candidates. |
| Connectivity test | `GET /v1beta/models?pageSize=1` | models.list; troubleshooting describes it as a read-only metadata call that validates the key. The docs do not state it is free, but it performs no generation. |

## 3. Curated catalog

Only **Stable** text-capable models were added, with the limits stated on their model pages
(input 1,048,576, output 65,536). **No prices.**

| App model ID | Native code | Temperature |
|---|---|---|
| `gemini-3.8-flash` | `gemini-3.8-flash` (latest update Sept 2026) | refused: docs say temperature "is silently ignored on Gemini 3.6 Flash and newer models" |
| `gemini-3.5-flash-lite` | `gemini-3.5-flash-lite` (latest update July 2026) | sent |

Excluded on purpose:

- `gemini-2.5-pro` and `gemini-2.5-flash` are deprecated. Google documents that from **2026-12-01**
  their requests "automatically route" to other models, which would be a silent model change.
- Preview models (`gemini-3-flash-preview`, `gemini-3.1-pro-preview`).
- `gemini-4-*` models: no stability badge on the listing, and an unexplained "64K / 1M" output figure.

The catalog is not seeded into SQLite and does not change defaults. Registering models remains a
deliberate configuration action (Batch 6).

## 4. Security decisions

- **Fixed host.** HTTPS to `generativelanguage.googleapis.com` only; no configurable base URL. The model
  code must match `^[a-z0-9][a-z0-9.-]{0,95}$`, so URLs, paths, queries, slashes and `models/` prefixes
  are rejected before any request. A model belonging to another provider is refused.
- **Credential handling.** The key is read from the `SecretStr` only inside the request and sent only as
  a header. It is validated as printable ASCII without spaces before use, and the local variable is
  deleted after the call. It never enters the URL, a log, an exception or a repr (`GeminiAdapter()`).
- **One attempt.**
  - `follow_redirects=False`: a 3xx is `response_invalid` and the key is never re-sent.
  - httpx performs no retries by default, and none were added.
  - `trust_env=False`: no proxy, netrc or certificate-path variables from the environment.
  - TLS verification is on.
- **Bounds.**
  - Overall deadline of `asyncio.timeout(timeout_seconds)`, plus connect ≤ 10 s and read/write/pool ≤
    the timeout.
  - Successful bodies are streamed with a 4 MiB cap, enforced by `Content-Length` and while streaming.
  - Error bodies are capped at 64 KiB and parsed only for enum tokens; their text is never used.
- **Errors.** Each failure is a `ProviderError` with a fixed category, raised without a chained raw
  exception.

  | Response | Category |
  |---|---|
  | 401, or 400 carrying `UNAUTHENTICATED` / `API_KEY_INVALID` / `authentication` | authentication |
  | 402, 403 | permission |
  | 404 | configuration |
  | 429 | rate_limited, retryable, `Retry-After` honoured only if 0 < s ≤ 3600 |
  | 503 | provider_unavailable, retryable |
  | 504 | timeout |
  | other 5xx | provider_unavailable, not retryable (the outcome is ambiguous) |
  | other 4xx | invalid_request |
  | 3xx | response_invalid |
  | connect failure | connection, retryable (the request was never sent) |
  | read timeout | timeout, not retryable |
  | other transport errors | connection |

- **Refusals and invalid responses.**
  - A blocked prompt, or a safety stop without text, is `invalid_request`.
  - Malformed JSON, an unexpected structure, invalid usage counts, or cached tokens greater than prompt
    tokens are `response_invalid`.
- **No silent model change.** A `modelVersion` other than the requested code (or a `code-…` version
  suffix) is rejected as `response_invalid`.
- **No silently ignored settings.** A `temperature` sent to a model that the docs say ignores it is
  refused before any request.
- **Cancellation** propagates after the `async with` stream closes the HTTP response. The gateway then
  records the attempt as `cancelled`.
- **Usage and cost.** Only provider-reported counts are used. Missing `usageMetadata`, or no recognised
  count, gives `unavailable`. An output count without a reported `candidatesTokenCount` stays `None`.
  The adapter never computes cost.

## 5. Tests

`backend/tests/ai/test_gemini_adapter.py` (mocked `httpx.MockTransport`) covers:

- request mapping (exact URL, no query string, header, body), optional fields omitted;
- response normalization and finish-reason mapping, thought parts excluded;
- provider-reported usage including thinking and cached counts, missing and partial usage, invalid usage;
- every HTTP error category and retryability, `Retry-After` bounds;
- blocked prompts and safety stops; malformed JSON; eight unexpected structures; unsafe request IDs;
- model substitution;
- oversized responses (declared and streamed); redirects 301/302/307/308 with one request only;
- no hidden retries on 429/500/503; transport failures; the overall deadline;
- cancellation closing the stream;
- unsafe model codes, a foreign provider, unusable credentials and invalid timeouts refused before any
  request;
- canary leak checks on errors, reprs and captured logs;
- the connectivity endpoint;
- catalog content, adapter wiring, and a test proving the suite cannot reach the real network;
- an end-to-end test through the real Batch 4 gateway, `SecretStore` fake and SQLite `UsageLedger`:
  the success row has provider-reported usage and NULL cost (no price configured); the 429 row is failed
  with unavailable usage; no key, prompt or completion appears in any ledger row.

| Command | Result |
|---|---|
| `uv run --frozen --extra dev pytest -q -p no:cacheprovider tests/ai/` | 158 passed, 1 skipped (opt-in Credential Manager test) |
| `uv run --frozen --extra dev pytest -q -p no:cacheprovider` (full backend) | **400 passed, 7 skipped**, 1 warning (Starlette/AnyIO deprecation), 77 s |

The 7 skips are: the opt-in Windows Credential Manager integration test, 5 opt-in Windows Job Object
smoke tests, and the directory-symlink test (`WinError 1314`, no symlink privilege). Frontend checks were
not run because no frontend file changed.

## 6. Paid calls — and one real unbilled request during development

No paid call was made. However, during development **one real HTTPS request reached Google**. My first
version made `create_ai_runtime(adapters=None)` register Gemini by default. The existing Batch 4 test
`test_provider_without_an_adapter_fails_without_attempt_or_fallback`, which relies on "no adapter"
default, then used the real adapter. It sent `POST /v1beta/models/provider-fast-v2:generateContent` with
the test's fake key `test-only-never-paid-key-84d2`, and Google rejected it with an authentication
error. No real key was involved, no generation ran, and nothing was billed.

Fixes:

- The Batch 4 default is restored (`adapters=None` registers nothing), and the API and worker pass
  `default_adapters()` explicitly.
- The new autouse `no_real_network` fixture makes every real `httpx` transport raise in all tests. The
  final full run of 400 tests passed with it active, and a dedicated test proves the real adapter is
  refused.

## 7. Unresolved issues and notes for review

- **Documentation gaps.**
  - The generateContent error JSON shape is not documented. The Interactions API errors page documents
    `{"error": {"code", "message"}}` with 401 for an invalid key, while troubleshooting implies a 400.
    The adapter therefore classifies by HTTP status and accepts either form for authentication.
  - Whether `candidatesTokenCount` excludes thinking tokens is inferred from `totalTokenCount`'s
    definition rather than stated directly.
- **Ambiguous outcomes keep a usage gap.** For a blocked or refused response, the gateway records the
  attempt as failed with unavailable usage, even if Google reported prompt usage. This follows Batch 4,
  where an error carries no usage.
- **`modelVersion` check** accepts the exact code or a `code-` suffix (for example `gemini-3.5-flash-lite-001`).
  If Google changes that format, a valid response would be rejected — visible as `response_invalid`,
  never silent.
- **No live verification.** Behaviour against the real API was not verified, because no live calls are
  allowed. An opt-in, explicitly named live smoke test remains future work.
- **Batch 6 question (unchanged).** `ai_usage.model_id` is NOT NULL, while the Gemini connectivity test
  uses `models.list` without a model. Batch 6 must decide how that probe is ledgered.
- OpenRouter has not been started, as required.
