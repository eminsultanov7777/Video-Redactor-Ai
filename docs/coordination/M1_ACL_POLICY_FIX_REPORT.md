# M1 ACL Policy Fix Report — PR #1

Response to `CODEX_FINAL_VERIFICATION_2.md`, which verified `c29500f7a4a414e0c2253667d5a037747625af2a`
with the verdict **BLOCK**: one new P1. The earlier ACL-initialization retry fix and the smoke-test
race fix passed and are left unchanged.

Fix commit: **`f27eeccf1cfe7b5e8e29d6f6191845d2c51ee710`** on `feature/m1-jobs`. This report is
committed on top of it. Normal push, no rebase, no force push, `main` unchanged, PR #1 not merged,
Codex verification worktrees untouched.

## 1. Root cause

`backend/app/storage/acl.py` decided privacy with a **blocklist**. `assess_descriptor()` reported an
allow ACE only if its SID was in `BROAD_PRINCIPALS` (Everyone, Users, Authenticated Users, …), and
silently ignored every other SID. A grant to any specific local group or user — Codex used
`CodexSandboxUsers`, `S-1-5-21-…-1002` — was therefore "private". `DataLayout.ensure()` accepted the
content-bearing root and created `db` under it.

## 2. New policy: permitted principals (allowlist)

A folder is private only if **every** allow ACE grants access to a permitted SID:

| Principal | SID | How it is determined |
|---|---|---|
| Current user | e.g. `S-1-5-21-…-1001` | Read from this process's access token: `OpenProcessToken` → `GetTokenInformation(TokenUser)` → `ConvertSidToStringSidW`. Not derived from a display name. |
| SYSTEM | `S-1-5-18` | constant |
| BUILTIN\Administrators | `S-1-5-32-544` | constant |
| OWNER RIGHTS | `S-1-3-4` | accepted **only if** the folder's owner SID is one of the three above. The owner is now requested (`OWNER_SECURITY_INFORMATION`) and parsed from the same binary descriptor. |

Everything else is not private. That includes any other user or group (built-in, local or domain),
CREATOR OWNER / CREATOR GROUP placeholders, and AppContainer capability SIDs (`S-1-15-3-…`).

- **SIDs only.** Decisions compare SID strings parsed from the binary descriptor. Account names come
  from `LookupAccountSidW` and are used only to make messages readable; a lookup failure never changes
  the decision.
- **Fail closed.**
  - If the user SID cannot be resolved, or the ACL cannot be read, `AclError` propagates and
    `ensure()` refuses ("could not be read").
  - NULL DACL, unknown ACE types and malformed descriptors keep their existing conservative results.
- **One assessment, two consumers.** Startup (`DataLayout.ensure()` → `assess_path`) and Settings →
  Diagnostics (`access_warnings` → `broad_access`) use the same assessment. Diagnostics can therefore
  never call a folder private that startup refuses. Well-known broad groups keep their friendly labels
  ("Everyone", "Users (conditional)") in messages.
- **Unchanged.**
  - New and empty roots still get the protected private ACL, which is read back.
  - Content-bearing roots are never re-permissioned.
  - Path and junction checks, and the failed-first-ACL retry, behave as before.

## 3. ACE types and inheritance

| ACE form | Treatment |
|---|---|
| `ACCESS_ALLOWED` (A) | SID must be permitted |
| `ACCESS_ALLOWED_OBJECT` (OA) | SID parsed after the object GUIDs; must be permitted |
| `ACCESS_ALLOWED_CALLBACK` (XA, conditional) | must be permitted; marked "(conditional)" in messages |
| `ACCESS_ALLOWED_CALLBACK_OBJECT` (ZA) | must be permitted; "(conditional)" |
| Inherited (`ID`) | same rule; an inherited grant from the parent is not exempt |
| Inherit-only (`IO`) | same rule (it grants access to the folder's contents); "(contents only)" |
| Allow with access mask 0 | grants nothing; ignored |
| Any deny type | never cancels an allow (no effective-access computation) |
| Any other ACE type, or a malformed ACE / descriptor | "requires review": not private |
| NULL DACL | "Everyone (no access list…)": not private |

## 4. Regression tests

All in `backend/tests/test_storage_security.py`, run on Windows:

| # | Requirement | Test |
|---|---|---|
| 1–3 | current user / SYSTEM / Administrators accepted | `test_the_permitted_principals_are_accepted` |
| 4 | unlisted local group rejected | `test_a_specific_unlisted_local_group_is_rejected` (Event Log Readers `S-1-5-32-573`) |
| 5 | unlisted local user rejected | `test_a_specific_unlisted_local_user_is_rejected` (local Guest `<machine>-501`) |
| 6 | inherited unlisted group rejected | `test_inherited_and_inherit_only_grants_to_unlisted_sids_are_rejected`; real: `test_real_inherited_grant_from_the_parent_is_refused` |
| 7 | object allow for unlisted SID rejected | `test_object_and_callback_allows_for_unlisted_sids_are_rejected` |
| 8 | callback/conditional allow for unlisted SID rejected | same test (XA via SDDL, callback-object via binary ACE) |
| 9 | unsupported allow form rejected | `test_unsupported_ace_forms_fail_closed`, `test_malformed_descriptors_fail_closed` (unchanged, still pass) |
| 10 | deny does not cancel an unapproved allow | `test_deny_aces_do_not_hide_an_unapproved_allow` |
| 11–12 | refused root unchanged, no sensitive folders | `_refused_unchanged` assertions in every `test_real_grant_*` test and the Codex reproduction: ACL identical before and after, none of `db`, `backups`, `logs`, `run` created |
| 13 | existing private roots still work | `test_an_existing_private_root_is_used_unchanged`, `test_an_existing_inherited_private_root_is_accepted_without_changes`, `test_a_new_root_under_a_shared_parent_is_still_created_private` |
| 14 | failed-first-ACL retry still works | `test_failed_first_acl_application_is_retried_never_skipped`, `test_a_root_whose_acl_keeps_failing_is_refused_on_every_start`, `test_crash_between_creating_and_securing_the_root_is_recovered` (unchanged, pass) |
| — | OWNER RIGHTS only for a permitted owner | `test_owner_rights_is_accepted_only_for_a_permitted_owner` |
| — | CREATOR OWNER and capability SIDs not permitted | `test_creator_owner_and_capability_sids_are_not_permitted` |
| — | unresolvable user SID fails closed | `test_an_unresolvable_current_user_fails_closed` |
| — | grant on a sensitive folder refused | `test_real_grant_on_a_sensitive_folder_is_refused` |

## 5. Real Windows integration results

These tests use real `icacls` grants and read the ACL through the actual Win32 APIs; no assessment is
mocked. All **passed** on this machine:

- `test_codex_reproduction_with_the_codexsandboxusers_group`: the exact Codex finding. A content-bearing
  root with full inheritable access granted to the local group `CodexSandboxUsers`
  (`S-1-5-21-2927970996-1333420768-1090772244-1002`, which exists here). Assessed not private and
  naming that SID; `ensure()` refused; ACL unchanged; no sensitive folder created. The test skips only
  on a machine without that group, and **it did run here**.
- `test_real_grant_to_a_builtin_local_group_is_refused`: Event Log Readers, present on every Windows.
- `test_real_grant_to_a_local_user_is_refused`: the local Guest account SID.
- `test_real_inherited_grant_from_the_parent_is_refused`: the group is granted on the parent and the
  root inherits it (verified `ID` flag).
- `test_real_grant_on_a_sensitive_folder_is_refused`: grant on `run`.
- `test_a_new_root_under_a_shared_parent_is_still_created_private`.

No elevation was needed: the tests only change ACLs of folders the test itself created.

Before writing the policy I checked it against real folders on this machine. The user's Temp folder
grants `CodexSandboxUsers` and a domain SID; LocalAppData and the profile carry AppContainer capability
SIDs. All three are correctly reported as not private. Python/pytest temp folders, which use a
protected `SYSTEM / Administrators / OWNER RIGHTS` ACL owned by the current user, are private. The
default data root (`%LOCALAPPDATA%\GTA6MediaStudio`) does not exist yet on this machine; when created,
it gets the protected private ACL, so the parent's capability SIDs are not inherited.

## 6. Commands and results

Run on the working tree of `f27eecc`.

| Check | Command | Result |
|---|---|---|
| Targeted | `uv run --frozen --extra dev pytest -q -p no:cacheprovider tests/test_storage_security.py tests/test_acl.py tests/test_paths.py tests/test_diagnostics.py tests/test_api_security.py` | 92 passed, 1 skipped |
| Backend suite | `uv run --frozen --extra dev pytest -q -p no:cacheprovider` | **233 passed, 6 skipped**, 1 warning (Starlette deprecation), 83.3 s |
| Windows smoke | `$env:STUDIO_RUN_WINDOWS_SMOKE='1'; uv run --frozen --extra dev pytest tests/test_windows_job_smoke.py -q -p no:cacheprovider` | **5 passed** |
| Frontend tests | `npm test` | **11 passed** |
| Typecheck / lint / build | `npm run typecheck`, `npm run lint`, `npm run build` | all passed |
| Audit | `npm audit` | **found 0 vulnerabilities** |
| OpenAPI ↔ client | regenerate `openapi.json`, `openapi-typescript`, compare with `frontend/src/api/schema.d.ts` | identical |
| Mergeability | `git merge-tree --write-tree origin/main HEAD` | clean (exit 0) |

**Skipped (6):** the 5 opt-in Windows smoke tests (run separately: 5 passed) and
`test_a_symbolic_link_data_root_is_rejected` (`WinError 1314`: this account cannot create directory
symbolic links). Junction protection (5 junction tests) and the stubbed symlink-logic test passed. No
frontend, API, job, database or M0 code changed; their tests are part of the 233 passing.

## 7. Remaining limitations

- **Stricter on hand-made roots:** a folder created by hand inside a parent that grants other
  principals (for example the user's Temp folder here, or LocalAppData with its capability SIDs) is
  refused. Startup explains which principals have access; the fix is a new `STUDIO_DATA_ROOT`, which
  the studio creates with the protected private ACL.
- **Permitted set is fixed:** a user who deliberately shares the data root with another account or
  group cannot do so. That is intended for M1.
- **Administrators are trusted:** members of BUILTIN\Administrators can read the data, as with any
  local administrator.
- **No effective-access computation:** a deny rule that actually blocks an unapproved allow still
  causes a refusal (errs towards refusing).
- **OWNER RIGHTS trust follows ownership:** if ownership of the folder later passes to a non-permitted
  account, the next start refuses.
- Carried over unchanged: the real directory-symlink test cannot run without the privilege;
  link-swap windows are narrowed but not eliminated; thread-backed work cannot be interrupted;
  redaction is pattern-based; one transient SQLite I/O error after a worker crash is possible.

## 8. Final SHA

- Fix: `f27eeccf1cfe7b5e8e29d6f6191845d2c51ee710`
- Pushed head of `feature/m1-jobs` (this report on top): given in the delivery message.
