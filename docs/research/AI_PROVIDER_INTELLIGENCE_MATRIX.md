# AI Provider Intelligence Matrix

**Purpose:** practical selection reference for the future GTA VI Media Studio AI team. This is a research snapshot, not a gateway configuration or a guarantee that a provider/model will remain available.

**Verified:** 2026-11-21. **Repository reviewed:** `feature/m2-ai-provider-gateway` at `3b932607e3fee63e54e0a0b28683108c68bc27a9`.

## Executive summary

- **Best no-charge hosted starting point:** Gemini 3.5 Flash-Lite (`gemini-3.5-flash-lite`) has official free-tier pricing and is aimed at high-volume agentic and simple processing work. Gemini 3.8 Flash (`gemini-3.8-flash`) is the stronger general candidate and supports tools, structured output, text/image/video/audio/PDF input, but its free-tier limits and access remain project-specific and can be restrictive.
- **Free is not synonymous with private.** Google says unpaid Gemini API requests may be used to improve products and may be reviewed by humans. OpenRouter's free endpoints have their own provider terms and can fail the project's existing `data_collection: deny` + `zdr: true` requirements. Hugging Face's router does not store request/response bodies for training, but forwards inference to external providers whose policies still matter.
- **Best privacy candidate:** local Ollama, where inference stays on the workstation if the application targets the local runtime and does not use a `:cloud` model. `qwen3.5:9b` is an officially listed local model with text/image support and a listed 256K context. Hardware and measured quality are constraints.
- **Best speed-oriented hosted backup candidate:** Groq GPT-OSS 120B (`openai/gpt-oss-120b`) has documented function/tool use, JSON structured-output capability, 131,072 context, and current published token pricing. Developer/free-tier availability and per-model quotas must be checked in the account; the published model table does not promise free inference.
- For factual work, models are drafting and triage tools, not authorities. Research needs citation-bearing source records and the Fact Checker must independently compare atomic claims with primary evidence. No model output alone should promote a claim to verified.
- The M2 `ModelGateway` stays authoritative. This matrix proposes candidates only; it does not add a provider, route, automatic failover, or change the configured default.

## Catalog and suitability snapshot

Capabilities and limits below are taken from official model/provider pages where available. “Not stated” means no value is asserted here. Prices/availability are volatile and should be checked again before enabling a model. Access labels describe provider terms/pricing, not guaranteed individual-account eligibility.

| Provider / route | Exact model ID | Useful capabilities and modalities | Context (official listing) | Tools / structured output | Access and pricing status | Rate limits / practical caveat |
|---|---|---|---:|---|---|---|
| Google Gemini API | `gemini-3.8-flash` | Text output; text, image, video, audio, PDF input; reasoning, search/URL context tools, code execution, file search | 1,048,576 input; 65,536 output | Function calling: yes; structured outputs: yes | Free availability is account/project dependent; paid price is shown on live pricing page (check at use time) | Per-project RPM/TPM/RPD and spend limits vary by model/tier; inspect AI Studio project limits. |
| Google Gemini API | `gemini-3.5-flash-lite` | Text output; text, image, video, audio input; cost-efficient, high-volume/agentic/simple processing | Model-specific current limit: recheck model page; do not infer from neighboring models | Confirm exact feature support on its current model page before relying on tool/schema constraints | Official pricing page lists free tier; paid standard currently $0.30/M input and $2.50/M output tokens | Per-project and model-specific quotas; free tier is explicitly subject to restricted rate limits. |
| OpenRouter (routed, free example) | `baidu/ernie-5.5-flash-preview:free` | Text input/output; advertised for knowledge work, agentic tasks and research | 1,024,000 | OpenRouter model page says tools and JSON-schema structured output supported | Verified $0 model price on OpenRouter on verification date; preview model; not a durable free entitlement | Free route has low limits (OpenRouter currently documents 20 RPM / 50 RPD for `:free`, with account conditions); provider-specific availability can vary. |
| OpenRouter (routed, free multimodal example) | `nvidia/nemotron-3.5-super-vl:free` | Text, image, documents, screenshots and video input; text output; visual reasoning | About 1M (OpenRouter listing) | Tools advertised; verify structured output against the selected endpoint | Verified $0 model price; endpoint eligibility/privacy remains provider-specific | Free cap and endpoint availability apply. Long context is a maximum, not a recommendation for routine prompts. |
| GroqCloud | `openai/gpt-oss-120b` | Text generation/reasoning; model and Groq docs list tool use and structured output | 131,072 | Tool use: supported; structured outputs: supported on documented endpoint/model | Published price: $0.15/M input, $0.60/M output; paid usage. Do not assume free inference. | Published Developer-plan example: 250K TPM, 1K RPM; actual account and model limits can differ. |
| GroqCloud | `openai/gpt-oss-20b` | Fast text generation, classification, short scripts/metadata | 131,072 | Tool use supported by Groq platform; verify model-specific strict-schema behavior | Published price: $0.075/M input, $0.30/M output | Published Developer-plan example: 250K TPM, 1K RPM; verify account limits. |
| Ollama local | `qwen3.5:9b` | Text and image input; text output; local inference | 256K (Ollama library listing) | Ollama supports tools and schema-constrained structured output at runtime; model behavior still needs tests | Local weights/inference have no per-token API price; hardware/electricity and storage are user costs | No hosted API quota when truly local; throughput/context depend on RAM/VRAM and runtime configuration. Listed model download is several GB. |
| Ollama local | `qwen3.5:4b` | Text and image input; smaller local alternative | 256K (Ollama library listing) | Same runtime-level tool/structured-output support; validate actual model quality | No hosted API price for local inference | Lower resource demand than 9B, but weaker reasoning and factual reliability are expected; benchmark locally. |
| Hugging Face Inference Providers (external route example) | `Qwen/Qwen3.5-9B` | Text/image family; hosted chat completion; provider support varies | 262,144 shown on HF model/provider listing | Some routed providers show tools and structured outputs; support differs by provider | Not a generally free endpoint. Latest HF docs say Free accounts have no included monthly Inference Provider credits; PRO and Team/Enterprise credits apply. A listed hosted route shows paid token prices. | Route/provider/availability and quotas depend on the selected serving provider. Pin provider and inspect its live model card/pricing before use. |
| Hugging Face Inference Providers (smaller local/download option) | `Qwen/Qwen3.5-4B` | Text/image family; suitable for low-cost classification and extraction experiments | Do not assume hosted context; check selected provider listing | Provider-dependent | Hosted inference is paid unless eligible account credits apply; local downloaded weights are a separate self-hosting route | Provider and hardware performance vary. Do not treat Hugging Face hosting as private local inference. |

### Capability interpretation

- “Tool calling” is a model/API feature, not permission to execute a tool. The application must validate tool names/arguments and apply authorization, least privilege, and human gates.
- “Structured output” is a constrained response aid, not proof that content is true. Always validate the result against Pydantic contracts and business rules.
- Multimodal input can help inspect licensed gameplay frames or supplied documents. It does not grant rights to ingest footage, faces, voices, or third-party content.
- None of the cited product pages establishes that a provider's public web/search grounding will reliably research GTA VI facts. Retrieval must preserve source URLs, timestamps and excerpts under source terms.

## Task-to-model routing proposal

“Primary” is a candidate for controlled trials, not an unconditional default. The local alternative is a privacy/continuity option and may need hardware profiling. Avoid silent provider fallback: one outbound attempt must stay attributable to one provider/model through the existing gateway and ledger.

| Task | Primary candidate | Backup candidate | Local alternative | Limitations / required controls |
|---|---|---|---|---|
| GTA VI research | Gemini 3.8 Flash (`gemini-3.8-flash`) for synthesis over supplied source packets; use search grounding only when its cost/privacy is approved | OpenRouter `baidu/ernie-5.5-flash-preview:free` only if the endpoint passes the enforced privacy filters; otherwise Groq GPT-OSS 120B (paid) | `qwen3.5:9b` with user-supplied sources | Model recall is not current sourcing. Store sources separately; no unsupported citations or scraping. Gemini free tier is inappropriate for confidential inputs. |
| Fact checking | Gemini 3.8 Flash or Groq GPT-OSS 120B to compare claim/source pairs | A separately configured, privacy-qualified route; do not use model self-review as independent evidence | `qwen3.5:9b` | A model can miss contradictions or invent support. It must only propose labels; deterministic evidence rules and human review decide claims. |
| Long-form scripts | Gemini 3.8 Flash for outline-to-scene drafting from an approved evidence pack | Groq GPT-OSS 120B (paid) or eligible OpenRouter endpoint after privacy screening | `qwen3.5:9b` where hardware permits | Long context is not equivalent to consistent narrative. Validate script schema, pacing, citations and rights-cleared asset references. |
| Shorts scripts | Gemini 3.5 Flash-Lite for low-cost variants; Gemini 3.8 Flash for final quality pass | Groq GPT-OSS 20B (paid, fast) | `qwen3.5:4b` | Free access can rate-limit or change; keep one approved source pack and test spoken timing/hook clarity. |
| Titles and descriptions | Gemini 3.5 Flash-Lite | Groq GPT-OSS 20B | `qwen3.5:4b` | Require human selection; avoid unsupported claims, misleading clickbait and keyword stuffing. |
| SEO and metadata | Gemini 3.5 Flash-Lite for transforming supplied keyword/analytics evidence | Gemini 3.8 Flash for nuanced packaging; OpenRouter free only if compliant and available | `qwen3.5:4b` | Models do not provide verified search-volume truth without a data source. Keep keyword evidence and source date attached. |
| Content classification | Gemini 3.5 Flash-Lite or Groq GPT-OSS 20B | Any qualified model with a validated JSON schema | `qwen3.5:4b` | Measure class-level precision/recall on an editorially labeled set; abstain on ambiguous/rights-sensitive classifications. |
| Summarization | Gemini 3.5 Flash-Lite for non-sensitive source material | Groq GPT-OSS 20B or OpenRouter free when endpoint policy allows | `qwen3.5:4b` | Preserve source locators and separate quotation from paraphrase; summary is not evidence on its own. |
| Quality assurance | Gemini 3.8 Flash for structured checklist findings; second-pass review from a distinct model only when cost and privacy approved | Groq GPT-OSS 120B | `qwen3.5:9b` | Do not let QA replace deterministic media checks (duration, audio peaks, missing media, subtitle timing) or mandatory human approval. |
| Local/private processing | Local Ollama `qwen3.5:9b` | Local `qwen3.5:4b` for constrained tasks | Same | Confirm local endpoint binding, telemetry/network behavior and that no `:cloud` model is selected. Local inference trades speed/quality for data control. |

## Privacy classification

This classifies the **access route**, not model weights alone. Data collection, retention and training depend on the provider endpoint, account tier, terms, settings and sometimes the particular feature.

| Access route | Collection / retention / training position | ZDR and technical enforcement | Sensitive project data? |
|---|---|---|---|
| Gemini API, unpaid/free access | Google terms say unpaid prompts and responses may be used to improve products; human reviewers may process them. Do not assume free API quota becomes private because an account has billing elsewhere; the exact project/access classification matters. | No application-level equivalent to OpenRouter endpoint filtering is documented in the reviewed Gemini materials. Avoid confidential data on unpaid route. | **No** for confidential scripts, unreleased material, credentials, personal data or private footage. Public facts may be considered after terms review. |
| Gemini API, active paid-billing project | Google says paid-service prompts/responses are not used to improve products; transient processing/caching may occur and data processing terms apply. Verify applicable terms, region and project billing status. | Privacy comes from contractual/account route; no per-request ZDR switch verified here. | **Conditional** after privacy/legal review; do not send credentials or unnecessary personal data. |
| OpenRouter routed model | OpenRouter is a transit/router service; each selected model endpoint has its own provider data practices. `:free` is a price variant, not a privacy label. | Preserve exactly `provider.data_collection = "deny"` and `provider.zdr = true`. OpenRouter says `deny` excludes providers that collect/store/train and `zdr` requires ZDR-eligible endpoints. If no eligible endpoint exists, fail closed; do not loosen either flag. Eligibility can remove otherwise free routes. | **Conditional only** when both constraints are enforced and the actual eligible endpoint/policy is acceptable. Free models may not be eligible. |
| GroqCloud inference | Groq says inference input/output is not retained by default; reliability/abuse investigation may cause temporary logging up to 30 days unless ZDR is enabled. Groq says it does not train on customer data absent explicit permission. | Groq offers account/data-control ZDR; confirm it is enabled for the account. Its route can be stronger than an unconfigured hosted API, but data residency and operational metadata still matter. | **Conditional** after enabling ZDR and reviewing service terms/residency. Not local/private. |
| Ollama local runtime (`qwen3.5:*`, no cloud suffix) | Ollama privacy policy says local prompts/responses stay on the device and are not collected. Weights run on local hardware. | Strongest technical boundary here when the app calls only loopback/local runtime and cloud routing is disabled. Verify host binding and network egress in the product. | **Best candidate** for sensitive drafts/source packs, subject to local device security and quality testing. |
| Ollama Cloud (`*:cloud`) | Ollama says cloud prompts are transient/not trained on; nevertheless content leaves the workstation and is processed by its service/hosting partners. | Ollama states no logging/training/ZDR terms for partner-hosted cloud models; this is a service promise, not local processing. | **Conditional**, not equivalent to local. Check route and current terms before use. |
| Hugging Face Inference Providers | HF says HF itself does not store routed request/response bodies for training and keeps debugging logs up to 30 days, but request goes to an external inference provider and its practices apply. | No single HF-level switch that guarantees ZDR at every provider was verified. Select a specific provider and review its privacy terms; avoid “best/cheapest” dynamic routing for sensitive data. | **Not by default.** Use only after provider-specific review and route pinning. |

### Privacy and cost implications for free-first routing

1. Gemini may be the most practical no-charge hosted test route, but unpaid access has the clearest training/reviewer caveat. Reserve it for public, non-confidential source material and explicitly tell users before enabling it.
2. OpenRouter free variants offer zero token price but can be rate-limited, provider-specific, and excluded by `data_collection: deny` + `zdr: true`. A privacy-constrained request must error if no compliant route exists. Do not fall back to `openrouter/free` or a less private endpoint silently.
3. Hugging Face’s monthly-credit position changed in current docs: Free users now have no included inference-provider credits; use paid/eligible credits or the local model route. Any credit amount/offer should be rechecked at enrollment.
4. “Zero retention” does not mean no metadata, no transient processing, no legal retention, or data residency. Treat it as one policy control and still minimize inputs.

## Recommended initial lineup for evaluation

1. **General quality / complex scripts / QA:** `gemini-3.8-flash` on paid or explicitly non-sensitive free access, after the account route and terms are confirmed. It is the strongest documented broadly capable Gemini candidate in this snapshot.
2. **Free-first routine transforms:** `gemini-3.5-flash-lite` for public-material summaries, metadata drafts and classification. Do not send confidential material on the unpaid route.
3. **Fast hosted alternative:** `openai/gpt-oss-20b` on Groq for small structured workloads; `openai/gpt-oss-120b` when quality needs justify paid usage. Enable Groq ZDR before considering non-public material.
4. **Privacy fallback:** local Ollama `qwen3.5:9b`; use `qwen3.5:4b` only where a benchmark demonstrates adequate results. Measure performance on the actual Windows workstation before promising long-form generation.
5. **Optional no-token-price experiments:** OpenRouter `baidu/ernie-5.5-flash-preview:free` and `nvidia/nemotron-3.5-super-vl:free`, only for non-sensitive material and only if both OpenRouter privacy constraints find an eligible provider. They are not production defaults; the ERNIE entry is a preview and free endpoints change.
6. **Hugging Face:** defer as a normal production route until a specific provider is chosen, contract/privacy conditions are reviewed, and cost/availability are recorded. The model ID alone does not identify who handles inference.

Before setting any default in the existing gateway, require a small task benchmark: factual claim extraction with source locators, script style/pacing, schema conformance, retries/timeouts, measured latency, actual usage/cost, and privacy-route verification. The model must be individually confirmed available; a provider connectivity test is not model availability evidence.

## Free-tier, capability and uncertainty notes

- Gemini rate limits vary per project, model and usage tier and are visible in AI Studio. The published quota page describes RPM, input TPM and RPD (plus model/tool-specific limits); a free label is not a capacity guarantee. Pricing pages can change and may treat grounding/tools separately.
- OpenRouter free `:free` variants are explicitly rate-limited; official pages currently describe a 20 RPM / 50 RPD limit, and failed requests may count toward daily limits. The free-model catalog is dynamic. Check model metadata and privacy eligibility at runtime or pin a reviewed catalog snapshot; never treat a page's current top list as stable.
- Groq's public Developer-plan limits/prices are not necessarily Free-tier limits. The model catalog includes paid entries and sales-only models; require a spend guard and user authorization before a paid provider is enabled.
- HF routed capabilities, prices and context are provider-specific. A model may appear at multiple endpoints with different schema/tool support and rate limits. The `Qwen/Qwen3.5-9B` reference is a live catalog listing, not a guarantee every account/provider can serve it.
- Ollama library tags can move. Pin a reviewed model digest/tag for reproducibility where possible. The listed context is not necessarily the runtime's allocated context; memory needs increase with context and model size.
- Provider and model claims were checked on **2026-11-21**. Candidate models, prices, limits, terms, endpoint-ZDR eligibility and free credits require re-verification before implementation/use. Community posts were not used as authoritative basis for claims.

## Official sources (checked 2026-11-21)

### Google Gemini

- [Models and model identifiers](https://ai.google.dev/gemini-api/docs/models)
- [Gemini 3.8 Flash model details](https://aistudio.google.com/docs/models/gemini-3.8-flash)
- [Gemini API pricing](https://ai.google.dev/gemini-api/docs/pricing)
- [Gemini API rate limits](https://ai.google.dev/gemini-api/docs/rate-limits)
- [Gemini API Additional Terms](https://ai.google.dev/gemini-api/terms) — unpaid and paid services/data use
- [Gemini API tools and structured output quickstart](https://aistudio.google.com/docs/get-started)

### OpenRouter

- [Current free models and rate-limit notes](https://openrouter.ai/collections/free-models/)
- [ERNIE 5.5 Flash Preview free model](https://openrouter.ai/baidu/ernie-5.5-flash-preview%3Afree)
- [Nemotron 3.5 Super VL free catalog listing](https://openrouter.ai/models)
- [OpenRouter pricing and plan restrictions](https://openrouter.ai/pricing)
- [Data collection deny and ZDR routing controls](https://openrouter.ai/docs/guides/get-started/sovereign-ai)
- [OpenRouter privacy policy and provider data practices](https://openrouter.ai/privacy)

### Groq

- [Supported model IDs, context and prices](https://console.groq.com/docs/models)
- [Rate limits](https://console.groq.com/docs/rate-limits)
- [Tool use overview](https://console.groq.com/docs/tool-use/overview)
- [Customer data retention and ZDR](https://console.groq.com/docs/your-data)
- [Billing tiers](https://console.groq.com/docs/billing-faqs)

### Ollama

- [Qwen 3.5 Ollama model library and context/tags](https://ollama.com/library/qwen3.5)
- [Ollama tool calling](https://docs.ollama.com/capabilities/tool-calling)
- [Ollama structured outputs](https://docs.ollama.com/capabilities/structured-outputs)
- [Ollama privacy policy](https://ollama.com/privacy)
- [Ollama cloud pricing, privacy and concurrency](https://ollama.com/pricing)

### Hugging Face

- [Inference Providers pricing and credits](https://huggingface.co/docs/inference-providers/main/en/pricing)
- [Inference Providers security/privacy and external-provider responsibility](https://huggingface.co/docs/inference-providers/security)
- [Provider catalog and provider selection](https://huggingface.co/docs/inference-providers/main/en/providers)
- [Chat completion capabilities, tools and response formats](https://huggingface.co/docs/inference-providers/en/tasks/chat-completion)
- [Qwen3.5-9B model and 262K context/tool-serving examples](https://huggingface.co/Qwen/Qwen3.5-9B)
- [Live provider/pricing/context/tool/structured-output listing for Qwen3.5-9B](https://huggingface.co/inference/models?model=Qwen%2FQwen3.5-9B)

---

This document is a research reference only. No provider calls, API credentials, account-specific quotas, or paid inference were used to prepare it.
