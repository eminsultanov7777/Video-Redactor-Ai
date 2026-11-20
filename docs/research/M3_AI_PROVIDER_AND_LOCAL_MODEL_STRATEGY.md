# M3 AI Provider and Local Model Strategy

Research snapshot: 2026-11-21. Repository HEAD checked: 2ff07c2ea7e8b68d4cdf1010709666929887c741. No credentials, API calls or inference used. Dynamic prices, quotas, IDs and terms must be rechecked before implementation.

## Executive summary

Use the existing ModelGateway with explicit task profiles. Begin with local Ollama for confidential material and one hosted API for public or approved content. Consumer chat subscriptions, API quotas, promotional credits, hosted inference, downloadable weights and local inference are distinct products. A free tier is not automatically private. Do not send unpublished scripts, footage, account data or credentials to cloud providers by default.

Initial order: (1) Ollama Qwen3.5 4B/9B quantized, benchmarked on the actual laptop; (2) Gemini API for public data after privacy/account review; (3) Groq GPT-OSS 20B for speed/quality comparison; (4) DeepSeek Flash for low-cost long-context comparison; then Mistral, Moonshot/Kimi, hosted Qwen and pinned Hugging Face routes. OpenRouter remains NO-GO for availability; keep models unknown and preserve all four existing privacy flags.

## Provider comparison

| Provider / exact candidate | API, cost and capability snapshot | Privacy, license, suitability |
|---|---|---|
| Ollama: qwen3.5:4b, qwen3.5:9b | Local runtime tags; library lists downloadable sizes and contexts. Tools/vision vary by tag. Runtime supports schema-constrained JSON; still validate output. | Truly local only with an approved local endpoint and cloud features off. Upstream model license must be checked by exact artifact. Strong local starting point. |
| Ollama: deepseek-r1:8b, deepseek-r1:14b | Local reasoning family; Ollama lists 128K context, but practical context depends on KV cache and available memory. | R1 weights are described as MIT, but distilled variants carry upstream Qwen/Llama license caveats. Useful critique assistant, not a source of facts. |
| Qwen API: qwen-plus (confirm current region/ID) | Alibaba Model Studio API is separate from open weights and consumer access. Pricing, trial credits and limits vary by region/account. Tool/JSON capabilities are model-specific. | Cloud privacy terms must be reviewed. Good multilingual and structured-output candidate after exact model verification. |
| DeepSeek API: deepseek-flash | Current official API pricing docs identify DeepSeek-V4.1-Flash-1017, 1M context, tool calls, JSON output and vision; API is metered, with peak/off-peak prices and account concurrency. | Hosted API, not private by virtue of model openness. Use public data until terms/account controls are approved. |
| Moonshot API: kimi-k2.5 (verify current API ID) | API billing and availability differ from Kimi consumer subscriptions. Context, tools, JSON and limits require checking against the exact API model and region. | Hosted data; obtain current retention/training terms before use. Candidate for long scripts and multilingual work, not yet approved. |
| Mistral API: select exact current Small/Large version from model catalog | Paid API pricing is published and model/version-specific. Docs expose tool calling and structured output for supported models. | Hosted privacy terms apply. Separate API terms from Apache/open-weight licenses. Promising second cloud provider after review. |
| Groq: openai/gpt-oss-20b, openai/gpt-oss-120b | Current Groq model table lists 131,072 context, prices and developer-plan quotas; hosted inference is metered/plan-limited. Tool and reasoning support are model-specific. | Cloud provider, not local merely because weights are open. Review retention terms. Candidate for fast routine transformations and comparison. |
| Gemini API: gemini-3.5-flash (verify exact current ID) | Limited free API tier for certain models; paid tier adds quota/features. Consumer Google AI plans do not establish API entitlement. Check exact model page for context, modalities, tools and JSON. | Google pricing docs distinguish free-tier content use for product improvement from paid-tier terms. Do not send confidential data on free tier. |
| Hugging Face Inference Providers: exact org/model plus provider | Pay-as-you-go routed inference; current docs list small monthly credits (Free $0.10; Pro/Team $2 at research time), subject to change. Model ID alone does not identify inference provider. | Review both HF and serving provider terms. Pin provider/model; never use dynamic best-provider routing for sensitive data. |

IDs, limits and current offers are snapshots, not an approved production catalog. Exact Qwen, Moonshot, Mistral and Gemini API identifiers must be revalidated against the relevant account/region. No claim of exact consumer subscription/API equivalence is made.

## Agent routing recommendations

| Role | Free-first cloud candidate | Local option | Quality candidate / caveat |
|---|---|---|---|
| Research Agent | Gemini Flash on public sources | Qwen3.5 9B | DeepSeek Flash or paid Gemini; retrieval must supply citations, model text is not evidence. |
| Fact-checking Agent | Gemini Flash with provided public sources | Qwen3.5 9B or R1 8B | DeepSeek Flash; atomic claims and source locators required, human/evidence rules control verification. |
| Scriptwriter Agent | Gemini Flash for cleared research | Qwen3.5 9B | Kimi or Mistral after benchmark; human approves facts, tone and rights. |
| Content Strategist | Gemini Flash | Qwen3.5 4B/9B | Mistral/Gemini paid; channel analytics are confidential, local by default. |
| Footage Analysis Assistant | No default cloud route for raw footage | Tested local vision-capable Qwen3.5 tag | Gemini vision only for approved clips; sample frames locally and confirm exact tag modality. Vision does not determine rights. |
| Metadata/SEO Agent | Gemini Flash on public facts | Qwen3.5 4B | Groq GPT-OSS 20B or Mistral; SEO assertions need current source data. |
| Quality Assurance Agent | Gemini Flash on cleared drafts | Qwen3.5 9B plus deterministic checks | DeepSeek/Mistral; rights, schema, claims and render QC stay deterministic. |
| Analytics Assistant | Gemini only on approved aggregates | Qwen3.5 4B/9B | Mistral/Groq after privacy review; aggregate locally and minimize cloud input. |

These are benchmark candidates, not automatic routing decisions or guarantees of free availability.

## Local hardware scenarios

Ollama download size is compressed artifact size, not required RAM/VRAM. Runtime also needs loaded weights, KV cache (which grows with context and concurrent sequences), runtime buffers, OS/GPU driver and application memory. Q4 reduces weight footprint; Q5 is larger and can improve fidelity. These are engineering estimates, not vendor promises. Long advertised context is not practical on constrained memory.

| Hardware available | Realistic first test | Constraints |
|---|---|---|
| 16 GB system RAM, low/integrated VRAM | 4B Q4; 7B/8B only with short context and CPU/offload trial | Use roughly 4K–8K context, one request; CPU generation may be slow. Avoid large vision workloads. |
| 32 GB RAM, modest VRAM | 9B Q4/Q5; R1 8B Q4; cautiously test 14B Q4 | More usable local drafting, but context/KV and desktop reduce headroom. |
| 8 GB VRAM | 4B–8B Q4/Q5 at moderate context | 9B may partially offload or fit tightly; do not promise full GPU residency or long context. |
| 12 GB+ VRAM | 9B Q5/Q8; test 14B Q4 at moderate context | 14B may approach the limit; 27B/32B requires more memory or CPU offload and may be slow. |

The laptop’s actual GPU, VRAM, RAM, disk and thermal configuration are unknown. Confirm them before selecting defaults. Reserve disk for multiple quantizations and updates. No tokens/sec estimates are given without reproducible hardware benchmarks. Measure latency, memory and quality on the target Windows device.

## Cost, privacy and licensing

Zero recurring API cost: Ollama local models, with hardware/power/time as costs. Gemini’s free API tier is limited and has a data-use caveat. Groq free/developer quotas are not durable capacity. HF credits are small and changeable. DeepSeek, Mistral, Qwen, Moonshot and other APIs require current per-model prices and account limits before budgeting. No monthly total is supportable without measured request volumes and tokens. Estimate as measured input/output tokens × current prices, plus tools, vision/audio, plan charges and taxes.

Keep raw footage, voice, unpublished scripts, project strategy and private analytics local by default. API keys/cookies never enter prompts. Cloud use needs explicit approval, data minimization, current terms review and a clear destination disclosure. A model's free tier is not evidence of privacy.

Weight licensing is separate from API terms. Verify exact version license, acceptable-use rules, attribution, redistribution and commercial rights. DeepSeek R1 describes MIT weights but distilled variants may derive from Qwen/Llama bases with additional license terms. “Open weights” is not synonymous with OSI-approved open source. AI licenses do not clear Rockstar/game footage rights.

## ModelGateway integration

Do not replace ModelGateway or permit direct agent SDK calls. Add thin adapters using current contracts, SecretStore, safe error taxonomy and fixed-point ledger. Maintain a curated catalog; never auto-refresh defaults. Resolve task profiles through the gateway with privacy class, allowed provider/model, context/output limits, schema and budget. Validate provider JSON with strict Pydantic models. Tool calls are proposals, never shell/FFmpeg execution. Preserve one ledger row per outbound attempt; unknown usage/cost remain NULL. No hidden retries, provider failover or local-to-cloud fallback. Local endpoints must be explicit loopback/local targets, not silently configurable remote hosts. Human approval remains required for rights decisions and publication.

OpenRouter settings remain unchanged: data_collection: deny; zdr: true; allow_fallbacks: false; require_parameters: true. Its model availability stays unknown unless a separate authoritative review changes the decision.

## M3 sequence and priorities

1. Confirm hardware and benchmark Qwen3.5 4B/9B Q4 locally on script, classification, metadata and sampled-frame tasks.
2. Add a loopback Ollama adapter through ModelGateway with strict JSON validation and no cloud fallback.
3. Trial Gemini API only on public data after account privacy/limit review.
4. Compare Groq GPT-OSS 20B and DeepSeek Flash using a fixed golden task set and budget cap.
5. Add Mistral, Kimi, hosted Qwen and Hugging Face one at a time after ID, terms and route verification.
6. Build evidence-led workflow: research package, claim ledger, content plan, script, rights-cleared assets, timeline proposal, narration/subtitles, render/QC, human review. Add analytics after the production pipeline.
7. Keep OpenRouter NO-GO and defer autonomous routing until evidence supports it.

## Unresolved research

- Actual laptop RAM/VRAM/GPU/disk and realistic throughput.
- Exact current regional IDs, free quotas, pricing and limits for Qwen, Kimi, Mistral and Gemini.
- Current provider-specific retention/training terms and account settings for every cloud route.
- Exact vision modalities, context behavior and structured output support for candidate model/API versions.
- Monthly usage assumptions and affordable spend ceiling.
- Commercial license and GTA footage/IP review.
- HF provider-specific privacy and availability for any chosen model.

## Official sources (accessed 2026-11-21)

- Ollama Qwen3: https://ollama.com/library/qwen3
- Ollama DeepSeek-R1: https://ollama.com/library/deepseek-r1
- Ollama documentation/FAQ: https://docs.ollama.com/faq
- Qwen Model Studio: https://www.alibabacloud.com/help/en/model-studio/
- Qwen model cards: https://huggingface.co/Qwen
- DeepSeek models/pricing: https://api-docs.deepseek.com/quick_start/pricing/
- DeepSeek concurrency: https://api-docs.deepseek.com/quick_start/rate_limit/
- DeepSeek R1 model/license: https://github.com/deepseek-ai/DeepSeek-R1
- Moonshot API docs/pricing: https://platform.moonshot.ai/docs
- Mistral model catalog/pricing/tools/JSON: https://docs.mistral.ai/models/ ; https://docs.mistral.ai/inference/pricing/ ; https://docs.mistral.ai/capabilities/function_calling/ ; https://docs.mistral.ai/capabilities/structured_output/
- Groq model catalog/rate limits/tools: https://console.groq.com/docs/models ; https://console.groq.com/docs/rate-limits ; https://console.groq.com/docs/tool-use/overview
- Gemini models/pricing/tools/JSON: https://ai.google.dev/gemini-api/docs/models ; https://ai.google.dev/gemini-api/docs/pricing ; https://ai.google.dev/gemini-api/docs/function-calling ; https://ai.google.dev/gemini-api/docs/structured-output
- Hugging Face provider pricing/mapping/security: https://huggingface.co/docs/inference-providers/pricing ; https://huggingface.co/docs/inference-providers/main/hub-api ; https://huggingface.co/docs/inference-providers/security
- OpenRouter feasibility report: docs/research/OPENROUTER_BATCH_8_3_EVIDENCE_REPORT.md (NO-GO)

Model/provider information was checked against these official docs on the research date where available. Qwen, Moonshot, Mistral and Gemini exact hosted IDs/quotas/prices are deliberately marked for account- and region-specific verification rather than inferred. No independent benchmark was used; hardware sizing statements are estimates.

## Ranked first tests

1. Ollama Qwen3.5 4B Q4 on actual laptop.
2. Ollama Qwen3.5 9B Q4, if memory/latency allow.
3. Gemini Flash API on public data only after privacy and free-tier review.
4. Groq openai/gpt-oss-20b within an explicit spend/quota limit.
5. DeepSeek deepseek-flash on public evidence with exact cost capture.
6. Current Mistral Small API ID.
7. Kimi/Moonshot, hosted Qwen and one pinned Hugging Face model/provider route after due diligence.

NO-GO: no confidential cloud inputs by default; no assumed free privacy; no availability inferred from catalog presence; no weakening OpenRouter restrictions.

