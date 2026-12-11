# Plan: Identity

Phase 9 adds Sign in with Google and confirmed account linking. Index and Checkpoint I: [plan.md](plan.md#phase-9-v63-sign-in-with-google).

**Phase brief:** [SPEC.md](../SPEC.md), [spec/auth.md](../spec/auth.md), [spec/github.md](../spec/github.md) and [spec/platform.md](../spec/platform.md). The [Phase 9 task list](../.omc/plans/phase9.md) takes precedence over the [design plan](../.omc/plans/google-login.md). C1–C17 refer to its corrections. AC numbers refer to the design plan.

Paths are relative to the repo root. `B` = `backend/src/ahoy`, `BT` = `backend/tests`, `F` = `frontend/src`, `FE` = `frontend/e2e`. Use the backend and frontend checks from the Phase 9 task list. Automated tests use mock providers.

## Phase 9: Sign in with Google

- [x] **T59: Spec and docs v6.3** (built, reviewed 2026-12-10)
  - **Acceptance:**
    - Every listed item is present. The `SPEC.md:147` non-goal and `spec/github.md:41` are revised. `grep -n Google` hits each new section. The sketches open without console errors.
  - **Verify:** Google references with `grep -n Google`, `git diff --stat` and a headless open of `start.html` and `settings.html`.
  - **Files:** `SPEC.md`, `spec/{auth,github,platform,changelog}.md`, `DESIGN.md`, `design/sketch/{start,settings}.html`, `AGENTS.md`, `.env.example`, `tasks/{identity,plan}.md`
  - **Deps:** none

- [ ] **T60: Identity schema and its consumers** ⚠
  - **Acceptance:**
    - AC 8. **Set-once identity** (`test_grants.py`, `test_store.py`)
      - As `ahoy_app`, updating a non-null `github_id` or `google_sub` raises (trigger); filling a NULL one succeeds.
      - CHECK rejects a user with neither identity; `google_sub` is unique.
      - The other grants are unchanged.
    - AC 14. **R7: no email to other users** (`test_api_sessions.py`): no `SessionOut` and no owner label returned to a non-owner contains an email; `is_owner` is correct for owner and viewer.
    - C9: on a disposable DB with GitHub-only, linked and Google-only users, downgrade refuses with data and revision intact. After deleting the Google-only user, downgrade restores grants and NOT NULL. Upgrade succeeds again.
    - C12: `/api/me` uses the handle as `login`, with nullable `avatar_url`. Status fields land in T61.
    - `alembic check` is clean. The backend check is green.
  - **Verify:** backend check and `alembic check`.
  - **Files:** migration `0004_google_identity`, `B/store/{models,auth}.py`, `B/harness/schemas.py`, `B/api/{me,sessions,sharing}.py`, `BT/test_{grants,store,migration_0004,api_sessions}.py`
  - **Deps:** T59. Gate 0 waived on 2026-12-10.

- [ ] **T61: GitHub token gating and status** ⚠
  - **Acceptance:**
    - AC 3 (repos and create half, C13): `GET /api/repos` returns `{github:"none", repos:[]}`. A repo `POST /api/sessions` → 409 `github_not_linked`.
    - AC 10. **Token loss** (`test_token_gating.py`, extending `test_auth_core.py` and `test_auth_flow.py`)
      - **GitHub-only user:** every failure path ends their sessions with 401 and a cleared cookie, on `_signed_in`, `check_repo_access` and `/api/repos` alike. The existing tests are unchanged. The paths are a refused refresh, missing tokens, a `CryptoError` and an expired refresh token.
      - **Linked user, same failures:**
        - tokens deleted, the session kept, `github="reconnect"`
        - the access cache invalidated: a shared repo session is 404 at once, not after 5 minutes
        - `/api/me/inaccessible-sessions` does not list their repo sessions
        - a document-session request makes no GitHub call
      - **Linked user with an undecryptable token row** (the key rotated): the read before the lock deletes the row and invalidates the caches, `/api/me` shows `github="reconnect"`, and the user stays signed in.
      - **Linked user whose refresh token has expired:** `/api/me` shows `github="reconnect"` without any repo call first.
      - **A user who linked a moment ago,** with a stale `user` object in a concurrent request, is not signed out.
      - **SSE:** an open stream on a shared repo session closes at the next 60-second re-check.
    - AC 11. **Revocation webhook** (`test_webhooks.py`): for a linked user, the tokens are removed, the Google login is kept and the caches are invalidated. For a GitHub-only user, the behaviour is unchanged.
    - AC 13. **Account deletion** (`test_account.py`): `DELETE /api/me` for `carol` (with `confirm_login`=her email) and for a linked user removes every row. `_revoke_grant` is not called for `carol`.
    - C11: skip `_revoke_grant` whenever there are no tokens.
    - C1 and C10: two concurrent token-loss calls for a GitHub-only user both get 401. The sign-out decision and delete run in one transaction under a lock on the user row. Test both commit orders against a competing link with T63.
    - The existing refresh, authz and webhook tests pass. The backend check is green.
  - **Verify:** backend check.
  - **Files:** `B/auth/deps.py`, `B/authz.py`, `B/api/{repos,me,sessions}.py`, `B/github/webhooks.py`, `B/store/{auth,webhooks}.py`, `BT/test_{token_gating,auth_core,account}.py`
  - **Deps:** T60

- [ ] **T62: Google OIDC** ⚠
  - **Acceptance:**
    - AC 1. **Google-only user basics** (`tests/test_google_auth.py`)
      - Mock Google sign-in as `carol` → `/api/me` gives `github="none"`, `google=true`, `avatar_url=null`.
      - No `github_tokens` row exists, and on later requests the call counter that T62 adds to `MockGitHub` stays at 0.
    - AC 2. **Document sessions** (`test_google_auth.py`): `carol` creates a Link session and an Upload session and steers each to a waypoint (mock provider).
    - AC 3 (sweep half, C13): `carol` gets 404 on every route of alice's shared public-repo session (fixture 7002), and in the existing private-repo and document sweeps.
    - AC 4. **ID-token rejection** (`tests/test_google_oidc.py`). Each of these cases → 400, with no user row and no cookie:
      - wrong `aud`, wrong `iss`, wrong `azp`
      - expired token, `iat` in the future beyond the leeway
      - bad signature, `alg=none`, HS256 signed with the client secret
      - wrong `nonce`, `email_verified=false`
      - unknown `kid` after one refetch

      JWKS unreachable → 503 (closed).
    - AC 5. **Callback and pre-auth cookie** (`test_google_oidc.py`)
      - Wrong or missing `state`, a missing pre-auth cookie or a replayed `code` → 400.
      - A GitHub-bound pre-auth cookie at the Google callback, or the reverse → 400.
      - Starting a second flow in another tab makes the first callback return 400 cleanly.
    - AC 13c. **Providers route** (`test_google_auth.py`): `GET /auth/providers` with no cookie → 200, and `google` reflects the config.
    - AC 15. **Redaction** (`test_log_redaction.py`): each Google pattern is redacted.
    - AC 16. **Config** (`test_app_config.py`)
      - Prod with only one Google variable set → ConfigError.
      - Neither set → `/auth/google/login` 404, and `GET /auth/providers` → `google:false`.
      - `--google mock` outside dev/test → ConfigError.
    - C3: a missing or empty `sub` or `email` gets 400 without a user row or cookie.
    - C5: MockGitHub `dave` has one installation with one visible fixture repo.
    - The backend check is green. Under C14, report a secret scan failure caused only by stale E2E artifacts that lack the Google canary. Every other test must pass.
  - **Verify:** backend check, including the authz sweep with `carol`.
  - **Files:** `B/auth/{google_oidc,google_mock,github_oauth,sessions,mock_login}.py`, `B/{config,cli,app,logging}.py`, `B/github/mock.py`, `BT/conftest.py`, `BT/test_{google_oidc,google_auth,authz_sweep,log_redaction,app_config}.py`
  - **Deps:** T61

- [ ] **T63: Link and reconnect accounts** ⚠
  - **Acceptance:**
    - AC 6. **Linking** (`tests/test_linking.py`)
      - `dave` links GitHub `dave` through the confirm screen → same `users.id`, `github_id` set, the cookie value rotated, an `identity_linked` log line.
      - Before Confirm, the DB is unchanged.
      - `erin` linking GitHub `alice` → `account_in_use`, no change.
      - Confirming a pending link or completing a link callback for a different session user → 400, no change. Reading another user’s pending link returns 404 (AC 13b).
      - Confirm without the CSRF header → 403.
    - AC 7. **Link race** (`test_linking.py`): a concurrent GitHub sign-in by `dave` and `carol`'s confirm to GitHub `dave` → exactly one owner of GitHub `dave`, never a 500, and no row with two different identities. Two orders, each tested deterministically:
      - **Sign-in commits first:** the confirm gets `account_in_use`.
      - **Confirm commits first:** the sign-in lands on carol's row, which is correct because the identity now belongs to her account.
    - AC 9. **Install bounce, and GitHub login while signed in** (`test_linking.py`): with `carol`'s session → redirect to `/settings?connect=github`, `github_id` stays NULL, and the session cookie is unchanged.
    - AC 12. **Reconnect** (`test_linking.py`): a linked user in `reconnect` completes GitHub OAuth for the same `github_id` → tokens saved without a confirm screen, `github="linked"`. A different `github_id` gives the confirm screen, then `link_conflict`, and no change.
    - AC 13b. **Pending link** (`test_linking.py`):
      - No response body, cookie or log line contains a GitHub token. The `ahoy_link` value is redacted in logs.
      - An expired or unknown `link_id` → 400.
      - Cancel removes the entry.
      - `GET /auth/link/pending` from a different session user → 404.
      - **Signed out:** `GET /auth/link/pending`, `POST /auth/link/confirm`, `POST /auth/link/cancel` and `POST /auth/{github,google}/link` each → 401.
      - **Prod cookie attributes** (`AHOY_ENV=prod` test settings): the cookie is named `__Secure-ahoy_link`, with `Secure`, `HttpOnly`, `SameSite=Lax`, `Path=/auth/link` and no `Domain`.
    - C2: the identity update and GitHub token save commit together. A failed token save rolls back the identity. Rotate the session cookie after commit.
    - C4: test GitHub → Google as well as Google → GitHub, including `account_in_use` for an occupied `google_sub`.
    - C10: confirm locks the user row in its transaction. Test both commit orders against token-loss sign-out.
    - C5 and C15: mock authorize reaches the real callback. Wrong PKCE verifiers and wrong Google nonces fail.
    - The backend check is green. Under C14, report a secret scan failure caused only by stale E2E artifacts that lack the Google canary. Every other test must pass.
  - **Verify:** backend check.
  - **Files:** `B/auth/{github_oauth,google_oidc,linking,sessions}.py`, `BT/test_linking.py`
  - **Deps:** T62

- [ ] **T64: Connected accounts, sign-in UI and E2E** ⚠
  - **Acceptance:**
    - AC 18. **E2E** (`frontend/e2e/identity.spec.ts`)
      - `carol` signs in with Google, sees the repo tab disabled, creates an Upload session and reaches a waypoint.
      - `dave` (Google) links GitHub through the confirm screen and sees the repo list.
    - C8: the dialog starts on Link when Repo is disabled. Arrow keys skip Repo and it cannot receive focus.
    - C16: show the reconnect notice in Settings and on Home.
    - The frontend check is green (including `gen:types:check`, required from this row on by C17). `npm run test:e2e` is green, and the secret scan passes on fresh artifacts with the Google secret canary (C6).
    - Match `start.html` and `settings.html` and break no Do/Don't in `DESIGN.md`. The integrated check covers AC 17 and 19.
  - **Verify:** frontend check, E2E, fresh-artifact secret scan and the matching sketches at 1440 × 900.
  - **Files:** `F/app`, `F/settings`, `F/home`, `F/session/session-page.tsx`, `frontend/openapi.json`, `F/api/schema.d.ts`, `FE/{backend,fixtures,identity.spec}.ts`, `design/sketch/{start,settings}.html` (references)
  - **Deps:** T63
