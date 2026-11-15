# AI Strategy, Model Routing & Skill Architecture
## GTA VI Content Factory & AI Agent City

---

### 1. Strategic Principles & AI Philosophy

Artificial Intelligence in the GTA VI Content Factory is treated as a **specialized, cost-metered utility**, never as a magical, unconstrained agent.

The AI operational philosophy is built on five core tenets:
1. **Deterministic Precedence:** If a problem can be solved with Python string manipulation, regular expressions, SQLite FTS5 queries, or math heuristics, **no LLM will be invoked.**
2. **Strict Runtime vs Developer Tool Boundary:** IDE authoring tools (Antigravity, Codex, Claude Code) are **developer-time only and are EXCLUDED from the runtime AI infrastructure**. They must never be invoked as part of automated production pipelines. Runtime production AI is strictly executed through isolated HTTP client drivers within the `AIModelRouter`.
3. **Four-Tier Model Routing:** Tasks are classified into tiers. A \$0.001 model is never used where a \$0.0001 model suffices, and no model is invoked where deterministic code works.
4. **Shared, Versioned Skills:** Prompts are not hardcoded strings in application code. They are stored in versioned declarative YAML files with strict input/output Pydantic schemas.
5. **Zero Vendor Lock-In:** All LLM interactions use an OpenAI-compatible unified interface, allowing instant provider switching if rates increase, APIs fail, or superior models emerge.

---

### 2. Four-Tier Model Hierarchy

```mermaid
graph TD
    REQ[Incoming Task Request] --> T0{Can deterministic code solve it?}
    T0 -- Yes --> D0[Tier 0: Pure Python / Heuristics / Regex<br/>Cost: $0.00 | Latency: <1ms]
    T0 -- No --> T1{Is it classification, tagging, or dedup?}
    T1 -- Yes --> D1["Tier 1 Catalog Model (Fast/Low-Cost)<br/>Provider: verified in config/model_catalog.yaml<br/>Cost: ~$0.05/1M tokens"]
    T1 -- No --> T2{Is it script synthesis or scene timing?}
    T2 -- Yes --> D2["Tier 2 Catalog Model (High-Performance)<br/>Provider: verified in config/model_catalog.yaml<br/>Cost: ~$0.60/1M tokens"]
    T2 -- No --> D3["Tier 3 Catalog Model (Flagship/Emergency)<br/>Provider: verified in config/model_catalog.yaml<br/>Cost: ~$3–$15/1M tokens<br/>*Requires explicit high-tier trigger*"]
```

#### Detailed Tier Specifications

| Tier | Function & Scope | Candidate Provider Categories | Target Latency | Estimated Cost / 1k Tokens |
|---|---|---|---|---|
| **Tier 0** | URL parsing, SHA-256 deduplication, word count validation, reading pace checks, regex extraction, FTS5 BM25 keyword search, token overlap (dense vector cosine similarity deferred). | Pure Python 3.11 Standard Library | $< 1\text{ ms}$ | **$0.0000** |
| **Tier 1** | Sentiment tagging, clickbait scoring, entity extraction (characters, weapons, vehicles), preliminary claim deduplication, title formatting. | Fast/Low-Cost Providers (Catalog Tier 1: Groq, DeepSeek, OpenRouter) | $150–350\text{ ms}$ | **~$0.00005–$0.0001\*** |
| **Tier 2** | 45-second script synthesis, 3-second hook generation, scene-by-scene visual cue mapping, fact synthesis, research summarization. | High-Performance Reasoning Providers (Catalog Tier 2: Groq, Poe, DeepSeek, OpenAI) | $600–1800\text{ ms}$ | **~$0.0004–$0.0008\*** |
| **Tier 3** | Long-form narrative structuring (Phase 4+), complex multi-leak contradiction resolution, emergency script rescue if Tier 2 fails quality gates. | Flagship Creative Providers (Catalog Tier 3: Anthropic Claude, OpenAI, Poe) | $2000–5000\text{ ms}$ | **~$0.003–$0.015\*** |

*\*Token prices are indicative market snapshots and must be verified against the active Model Catalog during Phase 3 implementation.*

---

### 3. Replaceable AI Model Router Architecture

The `AIModelRouter` abstracts external model providers behind a single unified interface. 

#### 3.1. Configurable Model Catalog (`config/model_catalog.yaml`)
To prevent hardcoded model ID deprecation and sudden API breaking changes, all model assignments are governed by a declarative catalog:

```yaml
# config/model_catalog.yaml
schema_version: "1.0.0"
models:
  - catalog_id: "tier1_classifier"
    provider: "groq"
    model_id: "verified_tier1_model_id" # Verified at Phase 3 implementation
    availability_status: "ACTIVE"       # ACTIVE, DEGRADED, DEPRECATED
    tested_at: "2026-11-15T00:00:00Z"
    pricing_snapshot:
      input_per_million: 0.05
      output_per_million: 0.08
    fallback_priority: 1

  - catalog_id: "tier2_scriptwriter"
    provider: "groq"
    model_id: "verified_tier2_model_id" # Verified at Phase 3 implementation
    availability_status: "ACTIVE"
    tested_at: "2026-11-15T00:00:00Z"
    pricing_snapshot:
      input_per_million: 0.59
      output_per_million: 0.79
    fallback_priority: 1

  - catalog_id: "tier2_scriptwriter_backup"
    provider: "deepseek"
    model_id: "verified_tier2_backup_model_id" # Verified at Phase 3 implementation
    availability_status: "ACTIVE"
    tested_at: "2026-11-15T00:00:00Z"
    pricing_snapshot:
      input_per_million: 0.14
      output_per_million: 0.28
    fallback_priority: 2
```

#### 3.2. Router Component Diagram

```mermaid
classDiagram
    class AIModelRouter {
        -dict providers
        -ModelCatalog catalog
        -dict skills_registry
        -LedgerService ledger
        +complete(skill_name, params, tier_override)
        +complete_structured(skill_name, params, response_model)
        -select_provider(tier)
        -handle_fallback(error, tier, attempt)
    }

    class IModelProvider {
        <<interface>>
        +call(prompt, max_tokens, temperature, json_schema)
        +get_cost_per_token()
        +get_health_status()
    }

    class GroqProvider {
        +call()
    }
    class PoeProvider {
        +call()
    }
    class DeepSeekProvider {
        +call()
    }
    class OpenRouterProvider {
        +call()
    }

    AIModelRouter --> IModelProvider
    IModelProvider <|.. GroqProvider
    IModelProvider <|.. PoeProvider
    IModelProvider <|.. DeepSeekProvider
    IModelProvider <|.. OpenRouterProvider
```

#### 3.3. Failover Cascade & Circuit Breakers
If the primary provider in the catalog fails (HTTP 429, 500, 503, or timeout), the router cascades based on `fallback_priority`:
1. **Tier 2 Scripting Cascade:**
   - **Priority 1 (Primary):** Catalog Tier 2 Primary (`fallback_priority: 1`) via Groq.
   - **Priority 2 (Secondary):** Catalog Tier 2 Secondary (`fallback_priority: 2`) via DeepSeek API.
   - **Priority 3 (Tertiary):** Catalog Tier 2 Tertiary (`fallback_priority: 3`) via Poe / OpenRouter.
2. **Circuit Breaker Policy:**
   - If a provider triggers 3 consecutive timeouts (>8s) or 429 rate limit errors within 60 seconds, mark the provider `DEGRADED` in memory for 5 minutes.
   - Automatically route all subsequent requests to Priority 2 without waiting for timeouts.

---

### 4. Versioned AI Skills Framework

Prompts are treated as immutable, version-controlled software artifacts stored under `skills/{version}/{skill_name}.yaml`.

#### 4.1. Declarative Skill Specification (Example: `skills/v1/script_short.yaml`)

```yaml
skill_name: "script_short"
version: "1.2.0"
description: "Generates high-retention 45-second GTA VI Shorts script with visual cue tags."
target_tier: "Tier 2"
parameters:
  temperature: 0.2
  max_output_tokens: 600
  top_p: 0.9

input_schema:
  type: "object"
  required: ["topic_title", "verified_facts", "hook_archetype", "target_seconds"]
  properties:
    topic_title:
      type: "string"
      maxLength: 120
    verified_facts:
      type: "array"
      items: { type: "string" }
      maxItems: 5
    hook_archetype:
      type: "string"
      enum: ["MYSTERY_QUESTION", "LEAK_DEBUNK", "HIDDEN_DETAIL", "SPECULATION_CHALLENGE"]
    target_seconds:
      type: "integer"
      minimum: 30
      maximum: 58

output_schema:
  type: "object"
  required: ["hook_text", "total_word_count", "estimated_duration_sec", "scenes"]
  properties:
    hook_text:
      type: "string"
    total_word_count:
      type: "integer"
    estimated_duration_sec:
      type: "number"
    scenes:
      type: "array"
      items:
        type: "object"
        required: ["scene_id", "voiceover", "b_roll_tag", "on_screen_text", "sfx_cue"]
        properties:
          scene_id: { type: "integer" }
          voiceover: { type: "string" }
          b_roll_tag: { type: "string" }
          on_screen_text: { type: "string" }
          sfx_cue: { type: "string" }

system_prompt: |
  You are the Senior Script Director for a premier GTA VI media channel.
  Your audience is hypothesized as 18-34 English-speaking gamers who know GTA VI Trailer 1 intimately (initial hypothesis, to be calibrated against incoming telemetry).
  Never use cliché filler words: do NOT say "Hey guys", "In this video", "Rockstar just blew our minds", or "Make sure to like and subscribe".
  Start INSTANTLY with the hook.
  Total script length must strictly adhere to 115 to 130 spoken words for a 45-second target (~2.6 to 2.8 words per second). For 50s target: 130-140 words; for 58s target: 145-155 words.
  Every scene must have a clear visual B-roll tag and dynamic on-screen text cue.
```

#### 4.2. Output Validation & Self-Healing
Every LLM response is parsed directly into a Pydantic v2 model:
* If JSON formatting is invalid, the router calls a deterministic JSON repair utility (`json-repair`).
* If Pydantic validation fails (e.g. missing required field), the router triggers **one immediate retry** passing the validation error back to the model as a self-healing correction prompt.
* If the retry fails, the job transitions to `FAILED` and raises a Telegram alert.

---

### 5. Token & Cost Minimization Tactics

To achieve the sub-$0.50 per-video budget, prompt engineering enforces aggressive token minimization:

1. **Context Pruning & Top-K Injection:**
   - Raw Reddit threads (often 10,000+ tokens) are **never** injected into the scriptwriting prompt.
   - Research Corp distills threads down to $\le 5$ atomic bulleted facts (max 150 words total) before passing to Production Corp.
2. **System Prompt Minification:**
   - System prompts are stripped of conversational niceties and whitespace bloat. Every system instruction is declarative and terse.
3. **Strict Max Token Clamping:**
   - For a 45-second script, output length is capped at `max_tokens = 600`. The LLM physically cannot run away with a 2,000-token verbose monologue.
4. **Zero Temperature on Classifiers:**
   - All classification, sentiment analysis, and entity extraction tasks use `temperature = 0.0`. This maximizes provider-side prompt caching (e.g., DeepSeek/Groq prompt caching) and guarantees reproducible JSON.
5. **No Token Waste on Subtitles:**
   - Subtitle alignment is handled entirely by local Whisper or local regex/string splitters. LLMs are **never** used to calculate word timestamps or SRT timecodes.

---

### 6. Offline Prompt Evaluation & Quality Harness

Before any skill is upgraded in `skills/v{N}/`, it must pass the automated offline evaluation harness:

* **Benchmark Dataset:** 25 curated reference topics with verified facts and historical retention metrics.
* **Automated Evaluation Rubric:**
  1. **Schema Compliance:** 100% valid Pydantic JSON parse on first attempt.
  2. **Word Count Strictness:** Script word count must fall within $122 \pm 8$ words for 45-second target pacing ($115–130$ words).
  3. **Hook Evaluation:** Sentence 1 length must be $\le 12$ words and pose a curiosity gap.
  4. **Lore Consistency:** Must not contain debunked claims stored in the Knowledge Base blacklist.
  5. **Cost Compliance:** Cost of generation must remain $\le \$0.02$ per execution.
* **Gating Rule:** A skill update cannot be promoted from `v{N}-draft` to `v{N}` production unless it scores $\ge 95\%$ on the benchmark suite.
