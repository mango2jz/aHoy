# Plan: GitHub

Tasks for GitHub clients and mock, repo sessions and the snapshot cache, webhooks, and the sign-in page / session list / repo picker UI. Index, dependency graph and checkpoints: [plan.md](plan.md). Status and deviations: [build-status.md](build-status.md).

**Phase brief:** [SPEC.md](../SPEC.md) (core) + [spec/github.md](../spec/github.md), [spec/auth.md](../spec/auth.md), [spec/sources.md](../spec/sources.md) (session routes).

Paths are relative to the repo root. `B` = `backend/src/ahoy`, `BT` = `backend/tests`, `F` = `frontend/src`, `FE` = `frontend/e2e`. Sizes and the definition of done: [plan.md → Task conventions](plan.md#task-conventions). Tasks are in build order.

## Phase 1: Foundation

- [x] **T19: GitHub clients + mock GitHub**
  - **Acceptance:**
    - `GitHubApp` Protocol + real impl: App JWT (RS256, `PyJWT`), installation token narrowed to one repo and `contents: read`, `can_mint_for(installation_id, repo_id)`, `resolve_ref`, `tree(sha)` (exposes `truncated`), `fetch_snapshot(repo, sha, dest, depth)` (token via `-c http.extraHeader` on that one process, scrubbed env; deletes denylisted files using `sandbox.paths.is_denylisted` from T3, never a second matcher; `chmod -R a-w`).
    - `GitHubUser` Protocol + real impl: `exchange_code` (PKCE), `refresh`, `get_user`, `list_installations`, `list_installation_repos`, `can_read_repo(repo_id)` via `GET /repositories/{id}`, `revoke_grant`.
    - One `httpx` client honouring `X-RateLimit-Remaining` and `Retry-After`.
    - `github/mock.py`: users alice, bob, mallory; `fixture/demo` (private, alice + bob) and `fixture/public` (public); both built from T31's fixture via `make_fixture_git.py`; tokens shaped `ghu_…`; test hooks to revoke access and remove a repo from the installation.
    - After `fetch_snapshot`: `.git/config` holds no token, denylisted files are gone, the tree is read-only.
  - **Verify:** `uv run pytest BT/test_github_client.py BT/test_github_mock.py` (`respx` for real HTTP shapes; a local bare repo for `fetch_snapshot`)
  - **Files:** `B/github/app_client.py`, `B/github/user_client.py`, `B/github/mock.py`, `BT/test_github_client.py`, `BT/test_github_mock.py`
  - **Deps:** T1, T3, T31 · **Size:** M

## Phase 2: Identity and GitHub

- [x] **T23: Repos, session creation, snapshot cache, private-repo notice API**
  - **Acceptance:**
    - `GET /api/repos`: repos from the user's installations (cached 60 s per user) plus the install URL.
    - `POST /api/me/private-repo-notice` (in `B/api/me.py` from T35) sets `private_repo_notice_ack_at`.
    - `POST /api/sessions {repo_id, ref?}` follows SPEC → Creating a session, steps 1, 2 and 4–7 (step 3, the session limit, comes in T28): access check; **409** for a private repo without acknowledgement; ref → SHA; tree size check (`truncated` → 422; >500 source files by SPEC's vendored/binary rules → 422; >200 MB → 422); create as `preparing` (201); background fetch under a lease, on-disk size check, `ready` or `failed`. (Starting the Overview is wired in T7.)
    - `GET /api/sessions` lists own sessions with current access; `GET /api/sessions/{id}` returns metadata incl. `status`.
    - `repo_cache.py`: `(repo_id, sha)` keyed, single-flight fetch, leases, LRU eviction above `REPO_CACHE_MAX_GB` that skips leased entries, transparent re-fetch.
    - **Spike:** check whether `GET /repos/{o}/{r}/commits/{sha}` resolves a commit that exists only in a fork; record the result in plan.md and, if so, require pasted SHAs to be reachable from a branch or tag.
  - **Verify:** `uv run pytest BT/test_api_repos.py BT/test_api_sessions.py BT/test_repo_cache.py`
  - **Files:** `B/api/repos.py`, `B/api/sessions.py`, `B/github/repo_cache.py`, `BT/test_api_sessions.py`, `BT/test_repo_cache.py` (`BT/test_api_repos.py` is small; the ack route is a short addition to `B/api/me.py`)
  - **Deps:** T3, T22 · **Size:** M

- [x] **T25: GitHub webhooks**
  - **Acceptance:**
    - `POST /webhooks/github` verifies `X-Hub-Signature-256` over the raw body (constant-time) before parsing; 401 otherwise. Deduplicates by `X-GitHub-Delivery` in `webhook_deliveries`.
    - `installation.deleted|suspend`, `installation_repositories.removed` → `authz.invalidate(repo_id)` for affected repos. `github_app_authorization.revoked` → delete that user's tokens and auth sessions, `invalidate_user`.
    - After `installation_repositories.removed`, the affected sessions return 404 immediately (success criterion 9).
  - **Verify:** `uv run pytest BT/test_webhooks.py` (valid, invalid, missing signature, replayed delivery, each event)
  - **Files:** `B/github/webhooks.py`, `BT/test_webhooks.py` (+ router wiring in `B/app.py`)
  - **Deps:** T22 · **Size:** S

## Phase 3: Overview end to end

- [x] **T26: Sign-in page, session list, repo picker, private-repo notice**
  - **Acceptance:**
    - Sign-in page: "Sign in with GitHub" and the one-sentence data notice from SPEC.
    - Home: own sessions (repo, ref, short SHA, status, last activity, "Shared"); "New session" opens the repo picker (search, branch dropdown, paste tag/SHA), and "Install on GitHub" when no repos. A 409 `private_repo_notice_required` shows the notice; acknowledging calls the ack route and retries.
    - Avatar menu with Sign out.
    - Shared markdown component: **no raw HTML**, links get `rel="noopener noreferrer nofollow"`.
  - **Verify:** `npm test` (raw HTML dropped, link rel, notice flow) and `FE/signin.spec.ts` (mock: sign in, pick `fixture/demo`, acknowledge notice, Overview appears, sign out → `/api/me` 401)
  - **Files:** `F/auth/sign-in-page.tsx`, `F/home/session-list.tsx`, `F/home/repo-picker.tsx`, `F/app/markdown.tsx`, `FE/signin.spec.ts` (notice dialog lives in `repo-picker.tsx`)
  - **Deps:** T38 · **Size:** M
