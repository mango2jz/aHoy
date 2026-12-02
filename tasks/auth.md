# Plan: Auth

Tasks for sign-in, login sessions, CSRF, `authorize()`, sharing, deletion and authorization for document sessions. Index, dependency graph and checkpoints: [plan.md](plan.md). Status and deviations: [build-status.md](build-status.md).

**Phase brief:** [SPEC.md](../SPEC.md) (core) + [spec/auth.md](../spec/auth.md), [spec/github.md](../spec/github.md).

Paths are relative to the repo root. `B` = `backend/src/ahoy`, `BT` = `backend/tests`, `F` = `frontend/src`, `FE` = `frontend/e2e`. Sizes and the definition of done: [plan.md → Task conventions](plan.md#task-conventions). Tasks are in build order.

## Phase 2: Identity and GitHub

- [x] **T35: Cookie sessions, token crypto, refresh lock**
  - **Acceptance:**
    - `crypto.py`: AES-256-GCM with `TOKEN_ENCRYPTION_KEY`, user id as associated data.
    - `sessions.start(user, tokens)` (called by T20's callback and mock login) stores encrypted tokens, creates an `auth_sessions` row (SHA-256 of the cookie value only), sets the cookie (`__Host-ahoy_sid` prod; `ahoy_sid` without `Secure` in dev/test), clears the pre-auth cookie, redirects to `/`. Idle 7 days, absolute 30 days, new value at every sign-in.
    - `current_user` dependency: 401 without a valid cookie; refreshes the GitHub token when <5 min from expiry under a per-user `asyncio.Lock` (re-read, refresh once, save both tokens in one transaction); ends the session if refresh fails.
    - `POST /auth/logout` deletes the row and clears the cookie. `B/api/me.py` is created here with `GET /api/me` (id, login, avatar); T23 and T14 add routes to it.
  - **Verify:** `uv run pytest BT/test_auth_core.py` (drives `sessions.start` directly with a mock-GitHub user: expiry, rotation, hash-only storage, no plaintext token in DB, wrong AAD fails, 2 concurrent near-expiry requests → 1 refresh, both 200)
  - **Files:** `B/auth/sessions.py`, `B/auth/crypto.py`, `B/auth/deps.py`, `B/api/me.py`, `BT/test_auth_core.py`
  - **Deps:** T36, T19 · **Size:** M

- [x] **T20: Sign-in flow + mock login** *(split with T35)*
  - **Acceptance:**
    - `GET /auth/github/login` sets a 10-minute signed HttpOnly pre-auth cookie holding `state` + PKCE verifier and redirects to GitHub with the S256 challenge.
    - `GET /auth/github/callback`: valid `state` → exchange code, `get_user`, upsert user by **numeric GitHub id**, hand off to `sessions.start(user, tokens)` from T35. Request with `setup_action` and no `state` → redirect to `/auth/github/login`, code discarded. Any other missing/mismatched `state` (constant-time) or missing verifier → 400.
    - `GET /auth/mock/login?user=` exists only with `--github mock` and `AHOY_ENV` dev/test, and uses the same `sessions.start` path.
  - **Verify:** `uv run pytest BT/test_auth_flow.py` (wrong state, replayed code, install redirect bounce, mock login absent in prod config)
  - **Files:** `B/auth/github_oauth.py`, `B/auth/mock_login.py`, `BT/test_auth_flow.py`
  - **Deps:** T35 · **Size:** M

- [x] **T21: CSRF, security headers, log redaction**
  - **Acceptance:**
    - Middleware: `POST`/`PUT`/`DELETE` need `Origin == APP_ORIGIN` **and** `X-Ahoy-CSRF: 1`, else 403. `/webhooks/github` is exempt.
    - Every response carries the CSP, HSTS (prod), `X-Content-Type-Options` and `Referrer-Policy` from SPEC.
    - `X-Forwarded-*` trusted only from `TRUSTED_PROXY_IPS`.
    - Logging filter redacts GitHub token patterns, cookie values and `Authorization` headers. Request logs hold user id, route, status, latency only.
  - **Verify:** `uv run pytest BT/test_security_middleware.py BT/test_log_redaction.py`
  - **Files:** `B/security.py`, `B/logging.py`, `BT/test_security_middleware.py`, `BT/test_log_redaction.py` (+ wiring in `B/app.py`)
  - **Deps:** T20 · **Size:** M

- [x] **T22: `authorize()` + access cache + sweep harness**
  - **Acceptance:**
    - `authz.load_session(user, session_id, action)` implements SPEC's authorization table exactly: 404 for invisible sessions, 403 for viewer write actions, owner delete skips the repo check, everything else needs both access parts (user `can_read_repo(repo_id)` with their own token + installation `can_mint_for`).
    - Cache per `(user_id, repo_id)`, 5 min, with `invalidate(repo_id)`, `invalidate_user(user_id)`, and a `fresh=True` bypass for SSE.
    - `BT/test_authz_sweep.py` enumerates every route: all `/api/*` (except `/api/health`) → 401 signed out; all state-changing → 403 without CSRF; every route with `{id}`/`{session_id}`/`{step_id}` must be in the sweep table (else fail) and is checked for owner / shared viewer / stranger per SPEC.
    - Revocation test with a frozen clock: hidden after the TTL, not before (success criterion 9).
  - **Verify:** `uv run pytest BT/test_authz.py BT/test_authz_sweep.py --cov=ahoy.authz --cov-branch --cov-fail-under=100`
  - **Files:** `B/authz.py`, `BT/test_authz.py`, `BT/test_authz_sweep.py` (adds user/session fixtures to `BT/conftest.py` from T36)
  - **Deps:** T21 · **Size:** M

## Phase 6: Multi-user

- [ ] **T27: Sharing + viewer mode**
  - **Acceptance:**
    - `PUT /api/sessions/{id}/sharing {shared}` (owner only). Turning sharing off calls `close_session_streams` so viewers' SSE closes immediately, and their next request gets 404.
    - Owner UI: share toggle and the session URL with a Copy button.
    - Viewer UI: "View only" badge; no wheel, mode switch, share toggle or "Allow blocked…".
    - E2E: alice shares `fixture/demo`; bob views read-only and gets 403 on steer; mallory gets "Not found"; alice unshares and bob's open view closes.
  - **Verify:** `uv run pytest BT/test_sharing.py BT/test_authz_sweep.py`, `npm test` (viewer mode hides controls), `FE/sharing.spec.ts`
  - **Files:** `B/api/sharing.py`, `F/app/share-control.tsx`, `F/app/viewer-mode.tsx`, `BT/test_sharing.py`, `FE/sharing.spec.ts`
  - **Deps:** T7, T22, T26 · **Size:** M

- [ ] **T29: Session and account deletion**
  - **Acceptance:**
    - `DELETE /api/sessions/{id}` (owner, no repo check) purges via `purge_sessions()` and closes its SSE streams.
    - `GET /api/me/inaccessible-sessions` lists own sessions hidden by lost access; Settings shows them with Delete.
    - `DELETE /api/me {confirm_login}` purges all sessions, tokens, auth sessions and settings, and best-effort revokes the grant (refresh first; failure logged without the token). Wrong `confirm_login` → 400.
  - **Verify:** `uv run pytest BT/test_account.py` and `npm test`
  - **Files:** `B/api/me.py`, `B/api/sessions.py`, `F/settings/danger-zone.tsx`, `BT/test_account.py` (wiring: mount `danger-zone` in `F/settings/settings-page.tsx`)
  - **Deps:** T14, T27 (both touch `sessions.py`/`me.py`) · **Size:** M

## Phase 8: v6: sources and known knowns

- [ ] **T46: Authorization for document sessions** ⚠
  - **Acceptance:**
    - `authorize()` for document sessions: every action owner-only, any other signed-in user gets 404 on every route, no repo check (the owner never loses access through GitHub). Repo sessions are unchanged.
    - `PUT /sharing` on a document session returns 422 `sharing_not_supported` for the owner.
    - The sweep checks every route on a document session for a second user (404) and stays at 100% branch coverage on `authz.py`.
  - **Verify:** `uv run pytest BT/test_authz.py BT/test_authz_sweep.py --cov=ahoy.authz --cov-branch --cov-fail-under=100`
  - **Files:** `B/authz.py`, `B/api/sharing.py`, `BT/test_authz.py`, `BT/test_authz_sweep.py`
  - **Deps:** T40, T27 · **Size:** M
