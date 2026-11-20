# OpenRouter Batch 8.3 Feasibility Evidence Report

**Access date:** 2026-11-21  
**Repository snapshot:** `feature/m2-ai-provider-gateway` at `1024d0870c0cf6aa5e77275c4917ad747f2d8434`  
**Recommendation: NO-GO for a positive availability check; keep OpenRouter models `unknown`.** Public model and endpoint metadata are useful catalog evidence, but the official documentation reviewed does not establish that a particular account/key can generate a particular model under the application's full privacy policy without a generation request.

## Executive conclusion

OpenRouter documents `GET /api/v1/models` and per-model endpoint metadata (linked from each model as `/api/v1/models/{model}/endpoints`). The catalog returns model slugs/IDs, canonical slugs, supported parameters, architecture, limits and pricing metadata. Per-model endpoint metadata describes providers/endpoints, status, pricing and fields such as `quantization`, `max_completion_tokens`, `supported_parameters`, `status`, and uptime metrics. The separate ZDR endpoint listing shows fields including `provider_name`, `model_name`, `model_id`, `quantization`, `pricing`, `context_length`, `max_completion_tokens`, `supported_parameters`, `status`, and uptime metrics. Its documented example does not show `is_zdr` or safety-retention fields; those must not be attributed to that response.

These endpoints can establish that OpenRouter lists a model and that metadata currently lists one or more endpoints. They do not establish that the current key/account will be permitted to generate, that a route will be selected for the exact future request, or that all account-level controls and request-level privacy preferences are jointly satisfied. OpenRouter documents privacy preferences as generation request routing options. The public ZDR endpoint is not documented as a complete account-specific authorization oracle. Metadata-only checks must therefore not set the application model to `available` absent authoritative evidence for the exact eligibility predicate.

No API key or credential was used, and no OpenRouter API request (including public metadata GET) was made for this report. This is documentation research only.

## Endpoint comparison

| Option | Proves | Does not prove | Credential / prompt / charge | Privacy fit / Batch 8.3 |
|---|---|---|---|---|
| A. Public catalog: `GET /api/v1/models` | Model appears in catalog; its returned `id` and `canonical_slug`; advertised architecture, supported parameters, context and pricing; optional `zdr=true` catalog filter returns models OpenRouter describes as having ZDR endpoints. | Key-specific access; exact endpoint chosen; account settings; that the chosen route satisfies both `data_collection=deny` and `zdr=true`; generation quota. | Docs show a Bearer token example; endpoint is public/catalog-style. No prompt. No documented generation-token charge; request limits/other charges are not thereby disproven. | Useful for discovery only. Not sufficient to mark available. |
| B. Model endpoint metadata: `GET /api/v1/models/{author}/{slug}/endpoints` (model object links through `links.details`) | Returned endpoint/provider records and advertised status, capabilities, parameters, pricing and limits. ZDR filtering/control is documented separately; the ZDR endpoint example does not show `is_zdr` or safety-retention fields. | Actual future routing decision, account-specific eligibility, complete interaction of request constraints, or definitive model generation access. Endpoint identifiers/slugs should be matched exactly; no heuristic `:free` stripping. | API reference documents endpoint; no prompt. No documented token charge; do not infer no request quota or other charge. Authentication requirements should be confirmed for the selected endpoint/version before implementation. | Best metadata candidate, but still insufficient absent official confirmation of the routing/privacy semantics. |
| C. Connectivity/authentication test: `GET /api/v1/key` | The key/account endpoint returns account/credit information and can evidence that a credential is accepted. | Model-specific access, routing, endpoint compliance, quota for that model, or successful generation. | Credential required; no prompt. Documentation describes key/account information, not a generation. It may expose account data internally; never put it in logs/results. No documented generation-token charge; request limits/other billing are separate questions. | Not model availability. Existing provider test must not update model state. |
| D. Generation-backed test | A carefully controlled request can demonstrate an actual response for that key/model/request at that time. | Future availability, stable route, or future quota. It may itself alter usage/billing. | Credential and prompt required; may incur charges or consume free quota. | Not suitable for Batch 8.3; prohibited here. Any future version requires separate product authorization, explicit charge disclosure/confirmation, and must preserve all privacy options. |

## Documented fields and semantics

### Public model catalog

Official reference: [List all models and their properties](https://openrouter.ai/docs/api/api-reference/models/list-all-models-and-their-properties), `GET /api/v1/models`.

The documented response includes `data[]` entries with `id`, `canonical_slug`, `name`, `architecture` (including `input_modalities`, `output_modalities`, `modality`), `context_length`, `supported_parameters`, `pricing`, and `links.details`. The API reference documents filters including `providers`, `supported_parameters`, `zdr=true`, and modalities. A catalog entry is not an authorization or generation-success assertion.

### Endpoint discovery

Official reference: [List all endpoints for a model](https://openrouter.ai/docs/api/api-reference/endpoints/list-all-endpoints-for-a-model), `GET /api/v1/models/{author}/{slug}/endpoints`, shown with Bearer authentication. The model catalog exposes a details link. The endpoint response documents per-provider metadata including model/provider names, model ID, context and output limits, supported parameters, pricing, status and uptime/latency metrics. These fields describe listed endpoints; they do not establish that the current key can use them.

OpenRouter separately documents a ZDR endpoint listing and an optional `zdr` filter on model discovery. The presence of a ZDR listing/filter does not, in the reviewed docs, prove that a particular user's account, guardrails, selected endpoint and actual request will all resolve to that endpoint.

## Privacy compatibility

The application must retain all four settings on every applicable generation request:

```json
{
  "data_collection": "deny",
  "zdr": true,
  "allow_fallbacks": false,
  "require_parameters": true
}
```

Official sources: [Provider routing](https://openrouter.ai/docs/guides/features/provider-routing), [Data collection preferences](https://openrouter.ai/docs/guides/features/data-collection), [Zero Data Retention](https://openrouter.ai/docs/guides/features/zdr), [Provider selection](https://openrouter.ai/docs/guides/features/provider-selection).

- `data_collection: deny` is a request-level provider-routing preference. The official data-collection guide describes it as excluding providers that store or train on inputs under OpenRouter’s data-collection categories. It is not proved by catalog presence for a particular account, and it does not mean no operational metadata exists.
- `zdr: true` requests ZDR-constrained routing. OpenRouter documents ZDR filtering/enforcement and account-level privacy settings and guardrails that may narrow eligible model groups. A discovered model does not prove an endpoint remains available to the current key under its account/key controls. If no eligible endpoint exists, fail closed; never retry with weaker settings.
- `allow_fallbacks: false` disables provider fallback for generation; it does not prove any eligible endpoint exists.
- `require_parameters: true` requires endpoint support for parameters actually present in the generation request. Eligibility therefore depends on that request's parameter set; generic model metadata cannot certify every future request.
- These are generation/provider-routing controls, not documented protections for catalog or metadata requests. Metadata calls send no prompt, but do not treat request privacy flags as protecting them. Account/key privacy settings and guardrails may further narrow eligible models, so public catalog/ZDR listings are not account-specific route guarantees.
- A listed model with no route satisfying all mandatory constraints should fail closed when generation is attempted. It must not be marked usable based only on the catalog or silently routed to a less private endpoint.

The official privacy and provider-selection documentation describes OpenRouter/provider data handling and controls, but it does not remove the uncertainty between advertised endpoint metadata and actual account/request routing. No claim is made here that ZDR means no metadata processing or that `data_collection: deny` is a universal no-retention guarantee.

## Answers to required questions

1. **Model listing endpoint?** Yes: `GET /api/v1/models`.
2. **Canonical IDs and parameters?** Yes: `id`, `canonical_slug`, `supported_parameters` are documented. Preserve exact IDs; do not infer variant equivalence.
3. **Provider/endpoint inspection?** Yes: per-model endpoint listing is documented and linked from model details.
4. **Key-specific generation eligibility?** Not established by catalog/endpoint metadata alone in the docs reviewed.
5. **Verify routing without prompt?** No documented endpoint was found that confirms the selected endpoint for the exact future generation request and account constraints. Metadata describes choices; it does not attest the actual route decision.
6. **Privacy preferences on metadata?** The docs describe them as provider routing options for generation/completion requests, not as metadata-call protections.
7. **Does `data_collection: deny` exclude unsupported providers?** It is documented as a routing preference that excludes noncompliant provider categories. The docs do not establish a separately queryable, account-specific eligibility proof. Preserve it on generation.
8. **Does `zdr: true` require ZDR support?** It requests ZDR routing; a non-ZDR route must not be treated as an acceptable fallback. The docs do not establish positive key-specific availability from endpoint listings.
9. **Can the other two flags be preserved?** Yes, they remain in the existing generation request preferences. Do not change them for a check.
10. **Listed model, no eligible route?** Fail the generation request under the strict routing preferences; never relax settings or infer success from catalog presence. Exact response/status semantics should be handled conservatively.
11. **Metadata charges?** The reviewed references do not document generation-token charges for metadata endpoints. This is not evidence of no request limits, no account/plan effects, or no other charges.
12. **Safest state absent proof?** `unknown`; leave generation blocked by existing availability gate.

## Recommended implementation decision

**No-go for marking OpenRouter models available from current documented evidence.** Keep the existing gateway behavior: model checks for OpenRouter are refused, availability remains `unknown`, and the strict privacy preferences are unchanged. Do not add a negative inference from missing endpoint rows unless ID matching and endpoint-list completeness are authoritatively documented.

Reopen Batch 8.3 only after one of the following is explicitly approved and documented:

1. Written authoritative confirmation from OpenRouter that the endpoint metadata is complete/account-relevant and precisely predicts routing under `data_collection=deny`, `zdr=true`, `allow_fallbacks=false`, and actual `require_parameters`, including exact ID mapping and failure semantics; or
2. A separately authorized, opt-in live evidence method. This report made no such request. A generation-backed check is not part of this recommendation and would need explicit charge disclosure/confirmation.

If later implementation is authorized, use the existing optional `ModelAvailabilityChecker` and M1 JobRunner only; no new queue, retry or fallback. Keep one ledger entry for each outbound attempt before network activity, NULL usage/cost, cancellation and key-replacement compare-and-set protections, fixed-host HTTPS, bounded parsing, no redirects, and mock-only automated tests.

## Limits and uncertainties

- Documentation does not specify whether metadata calls incur request limits or non-token/account charges.
- Account-level guardrails, route state, endpoint completeness, status codes and exact request-to-provider decision are not proven by the public metadata response.
- No credentials, live API requests, generation requests, or community claims were used as evidence.
- Access date is 2026-11-21; recheck official docs before any later implementation because APIs and policies can change.

## Official sources (accessed 2026-11-21)

- [List all models and their properties](https://openrouter.ai/docs/api/api-reference/models/list-all-models-and-their-properties) — supports catalog claims for `id`, `canonical_slug`, `supported_parameters`, metadata fields, filters and `links.details`.
- [List all endpoints for a model](https://openrouter.ai/docs/api/api-reference/endpoints/list-all-endpoints-for-a-model)
- [Get a model by its slug](https://openrouter.ai/docs/api/api-reference/models/get-model) — exact model lookup.
- [Preview ZDR endpoint availability](https://openrouter.ai/docs/api/api-reference/endpoints/list-endpoints-zdr) — separate ZDR listing; its example does not show `is_zdr` or safety-retention fields.
- [Get current API key](https://openrouter.ai/docs/api/api-reference/api-keys/get-current-key) — key/account metadata for the connectivity-test comparison, not per-model eligibility.
- [Provider routing](https://openrouter.ai/docs/guides/features/provider-routing)
- [Provider selection](https://openrouter.ai/docs/guides/features/provider-selection)
- [Data collection preferences](https://openrouter.ai/docs/guides/features/data-collection)
- [Zero Data Retention](https://openrouter.ai/docs/guides/features/zdr)
- [OpenRouter Privacy Policy](https://openrouter.ai/privacy)

