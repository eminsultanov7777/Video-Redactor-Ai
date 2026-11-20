# Independent M2 Remediation Audit: Gemini Model Availability

**Verdict: PASS WITH FINDINGS**  
**Audited HEAD:** `a446f2f6dfd996f90614a9516aa8ed707cfcb54d`  
**Previous Batch 8.2 implementation:** `29effbe7e5b5fdbb8804ae9e0df45377d679d0af`  
**Intermediate commit:** `57a11b95fe4c70d5641bfeb1e13b910a84c6b1ec`  
**Branch:** `feature/m2-ai-provider-gateway`

## Summary

Both prior medium findings are fixed. Availability descriptions disclaim generation access, quota and tier; ambiguous and malformed 404s fail inconclusively while preserving prior model state. One additional status-vocabulary mismatch remains: a model listed without `generateContent` is represented as `unavailable`, but API/UI text equates that state with “not found.” Align this before implementing another provider availability check.

## Findings

### Medium — `unavailable` conflates “not found” and “no text-generation method”

`backend/app/ai/adapters/gemini.py:173-175` returns `available=False` when a valid model is listed but omits `generateContent`. The same boolean is returned for an explicit model-not-found response at `:164-166`. But `backend/app/api/ai.py:85-88` documents `unavailable` as the provider reporting the model “not found,” and `frontend/src/pages/ai/ModelsPage.tsx:6-9` labels it “Not found by provider.” `backend/tests/ai/test_model_check.py:137-139` confirms this case using a listed model supporting only `embedContent`. This is a UI/API semantics defect, not a security or generation-gate bypass. Minimal fix: label and describe the state as “not available for text generation,” or split the states if callers must distinguish a missing model from an unsupported method. Retain the caveat that metadata does not confirm key access, quota or tier.

### Low — intermediate commit was not documentation-only

`57a11b95` changes three roadmap documents and `backend/tests/ai/test_model_check.py` (two OpenRouter guard tests). It changes no OpenRouter implementation or availability behavior, so Batch 8.3 remains unimplemented and OpenRouter models remain `unknown`. Keep future summaries precise about the commit scope.

## Verification

- `backend/app/ai/contracts.py:182-190` defines `available` as metadata-confirmed and disclaims generation access, quota, free-tier eligibility and privacy tier.
- `backend/app/api/ai.py:85-88,111-113` documents metadata status and says `usable` means the gateway will attempt generation, not that the provider guarantees acceptance. `backend/app/ai/admin.py:128-130` says the same.
- `frontend/src/pages/ai/ModelsPage.tsx:6-9,39-52,73-76` uses “Listed by provider metadata” for the positive state and explains generation access, quota and free-tier eligibility are not confirmed. The page says model confirmation is not supported “yet” at `:48-52`; this is accurate for the frontend (no model-check control found), although the backend API endpoint exists.
- `backend/app/ai/manager.py:55-71` blocks generation unless provider/model are enabled and availability is `available`. This permits an attempt, consistent with the caveats.
- `backend/app/ai/adapters/gemini.py:87-90,148-175,265-273,321-338` accepts only `model_not_found` or `MODEL_NOT_FOUND`. Error parsing is bounded at 64 KiB (`:68-69`), inspects only enum-like fields, and does not surface raw provider text.
- `backend/tests/ai/test_model_check.py:142-168,182-200,250-261` covers explicit versus generic/malformed/empty/HTML/oversized 404s, safe errors and preservation of previous availability. Mock transports are used; no live requests were made.
- OpenRouter remains unchanged: `backend/app/ai/adapters/openrouter.py:72-80` sends `data_collection=deny`, `zdr=true`, disables fallback. `backend/tests/ai/test_model_check.py:472-500` verifies checks are refused without credential access or a network request. These are guard tests, not Batch 8.3 support.
- Remediation diff from `29effbe` contains 11 intended source/test/schema/roadmap files; it excludes the research matrix and prior audit report. `git diff --check` passed.

## Tests

- Focused: `uv run --frozen --extra dev pytest tests/ai/test_model_check.py -q -p no:cacheprovider` — **51 passed**, one Starlette/AnyIO deprecation warning.
- Full: `scripts/check.ps1` — **608 passed, 7 skipped**, one same deprecation warning; API contract current; frontend type check, lint and tests passed (**35 tests, 4 files**); script exited 0. Skips include Windows Credential Manager integration, Windows Job Object smoke tests and a real symlink test skipped because this process lacks Windows symlink privilege. No provider API calls or credentials were used.

## Git and workspace

- Feature branch and `origin/feature/m2-ai-provider-gateway` both resolve to audited HEAD `a446f2f6...`.
- Local `main` is `4ee06aee...`; current remote `main` is `48d503a0...`, the GitHub merge commit for PR #1 containing M1. Remote main has advanced since the earlier 4ee snapshot; this audit did not change it.
- Research matrix and prior audit report hashes match the pre-audit snapshot. The three pre-existing `.patch` files retain their recorded SHA-256 hashes.
- `backend/openapi.json` retained its pre-run SHA-256 `EC282310DEC8B4013E066455273E05CA0AA930D029C76946C6B2A9FE0DC8169A`. No tracked files changed; pre-existing untracked patches and documents remain.

## Recommendation

**Proceed after a small status-vocabulary correction.** Update the API description and UI label for `unavailable` before adding OpenRouter checking, so Batch 8.3 does not encode this ambiguity. Preserve OpenRouter privacy restrictions and leave its availability `unknown` until a provider-supported check can establish it without weakening those restrictions. The seven skipped environment-dependent tests remain limitations, not newly introduced remediation failures.
