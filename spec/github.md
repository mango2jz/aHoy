# Spec slice: GitHub — repo listing, repo sessions, snapshots, webhooks

Part of [SPEC.md](../SPEC.md) (v6.1). Read the core first; this slice holds the GitHub App integration: repo listing, repo session creation, the repo cache and webhooks.
Decisions: D15 · Plan: [tasks/github.md](../tasks/github.md) · Often read with: [auth.md](auth.md), [sources.md](sources.md) (session routes)

## User stories

- **US12 Connect repos:** If the aHoy GitHub App is not installed on any repo I can access, I see "Install on GitHub", which opens GitHub's install page. There I choose an account or org and pick **only the repos** aHoy may read. Returning to aHoy, those repos appear in the repo picker.
- **US10 Remote badge:** A persistent "Remote: Gemini" badge reminds me that code is being sent to Google. The first time I open a **private** repo, aHoy shows a one-time notice saying its code will be sent to Google, and I must acknowledge it before the session is created.

## GitHub integration (D15)

**Listing repos** (`GET /api/repos`): `GET /user/installations`, then `GET /user/installations/{id}/repositories` for each, with the user's token. The result is exactly the repos the user may open. Cached per user for 60 s. "Install on GitHub" links to `https://github.com/apps/<app-slug>/installations/new`.

**Creating a repo session** (`POST /api/sessions {source: {kind: "github_repo", repo_id, ref?}}`) returns quickly; the slow part runs in the background. Link and Upload sessions are under "Session creation".
1. Access check for the user on `repo_id` (both parts above).
2. If the repo is **private** and the user has not acknowledged the private-repo notice (`POST /api/me/private-repo-notice`), return **409** `private_repo_notice_required`. Nothing is created.
3. Per-user session limit and quota checks (see "Limits").
4. Resolve `ref` (default branch if empty) to a full commit SHA with `GET /repos/{owner}/{repo}/commits/{ref}`.
5. Size check with `GET /repos/{owner}/{repo}/git/trees/{sha}?recursive=1`:
   - `truncated: true` → refuse (the tree is too large to list, so it is over the limit).
   - Count **source files**: blobs not under a vendored path (`node_modules/`, `vendor/`, `third_party/`, `dist/`, `build/`, `.git/`) and not binary or minified by extension (images, fonts, archives, `*.min.js`, `*.map`, `*.lock`). More than 500 → refuse.
   - Sum of all blob sizes over 200 MB → refuse.
   - Refusals return **422** with the reason; no session is created.
6. Create the `Session` row with `status = "preparing"` and return it (201). The client polls `GET /api/sessions/{id}` every second while it is `preparing`.
7. In the background: fetch the snapshot into the **repo cache** (below), check its on-disk size (`.git` included) is under 200 MB, then set `status = "ready"` and start the **Intake** step (see "Session creation" for its recovery and retry rules). Any failure sets `status = "failed"` with a reason.

**Repo cache:**
- Key: `(repo_id, commit_sha)`. Path: `${REPO_CACHE_DIR}/<repo_id>/<sha>/`. Content at a SHA never changes, so entries are shared between users safely; access always goes through `authorize` first.
- Fetch: `git init`, then `git -c http.extraHeader="Authorization: Basic base64(x-access-token:<installation token>)" fetch --depth=${GIT_HISTORY_DEPTH:-20} https://github.com/<owner>/<repo>.git <sha>`, then `git checkout --detach <sha>`. The token is passed only on the command line of that one process (never in `.git/config`, the remote URL or the environment of anything else), and the process runs with a scrubbed environment.
- **Submodules are not fetched** (they appear as empty directories) and **Git LFS files stay as pointer files**. The source map notes both.
- After checkout, **denylisted files are deleted from the working tree**, then the snapshot is made read-only (`chmod -R a-w`) and is never modified again.
- `git log` / `git blame` see up to `GIT_HISTORY_DEPTH` commits; deeper history shows as a shallow boundary.
- Concurrent requests for the same key fetch once.
- **Leases:** session preparation and every running step hold a lease on their snapshot. Eviction (LRU above `REPO_CACHE_MAX_GB`, default 20) never removes a leased snapshot. An evicted snapshot is re-fetched transparently on next use with a fresh installation token.
- **Refs and pasted SHAs:** GitHub may resolve a commit that exists only in a fork of the repo. So a ref is accepted when it is the default branch or exactly an existing branch or tag name. Any other ref GitHub resolves (a full or short SHA, `refs/pull/N/head`, …) must be reachable from the default branch (compare status `identical` or `behind`), else 422 `ref_not_on_default_branch`. Repo visibility and default branch are read by repo id at creation, not from the cached listing.

**Webhooks** (`POST /webhooks/github`):
- Verify `X-Hub-Signature-256` (HMAC-SHA256 over the raw body with `GITHUB_WEBHOOK_SECRET`, constant-time compare) before parsing. Reject with 401 otherwise. Deduplicate by `X-GitHub-Delivery`.
- `installation.deleted` / `installation.suspend`: drop all cached access results for that installation and for the listed repos. `installation_repositories.removed`: drop them for the removed repos. Any `installation` or `installation_repositories` event also clears the 60 s repo listings. A delivery is recorded in the same transaction as its database effects, so a failed delivery is processed again on redelivery.
- `github_app_authorization.revoked`: delete that user’s stored GitHub tokens and invalidate both the repo access and repo list caches. End all login sessions for GitHub-only users. Linked users keep their aHoy sessions through Google.
- Webhooks only make revocation faster. Correctness never depends on them, because `authorize` re-checks with GitHub at least every 5 minutes.

**Rate limits:** all GitHub calls go through one client that honours `X-RateLimit-Remaining` / `Retry-After` and backs off. Repo listing and access checks are cached as above.

## API

All `/api/*` rules from the core apply (cookie, `authorize`, CSRF).

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/api/me/private-repo-notice` | Acknowledge the one-time private-repo notice |
| `GET` | `/api/repos` | Repos the user can open through the App, plus the install URL |
| `GET` | `/api/sessions/{id}/files?path=&start=&end=` | Code viewer source from a repo session's snapshot (sandboxed, denylist applies) |
| `POST` | `/webhooks/github` | GitHub App webhooks (signature-verified, no cookie) |

## Tests

- **Backend unit tests (pytest):**
  - Webhook signature: valid, invalid, missing, replayed delivery id
- **Backend integration tests (pytest, mock provider, `--github mock` / `respx`, real Postgres, `httpx.AsyncClient`):**
  - Session creation (repo half): private repo without acknowledgement → 409; truncated tree → 422 (full bullet in [sources.md](sources.md))
