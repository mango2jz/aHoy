# Spec slice: Auth — sign-in, login sessions, authorization, sharing

Part of [SPEC.md](../SPEC.md) (v6.1). Read the core first; this slice holds GitHub sign-in, cookies, CSRF, `authorize()`, sharing and account deletion.
Decisions: D13, D14 · Plan: [tasks/auth.md](../tasks/auth.md) · Often read with: [github.md](github.md) (repo access checks)

## User stories

- **US11 Sign in:** I open `https://<ahoy-host>/` and click "Sign in with GitHub". GitHub asks me to authorize aHoy, then I land on my session list. aHoy never asks me for a password.
- **US13 Sign out and delete:** "Sign out" ends my session on this device. "Delete my account" removes all my sessions, nodes, tokens and settings from aHoy after I type my GitHub login to confirm.
- **US14 Share view-only:** In a session's menu I switch "Shared" on. aHoy shows the session URL with a Copy button. Anyone who signs in **and** can read that repo on GitHub can open the URL and see the tree, read waypoints and open code. They see a "View only" badge and no wheel. Switching "Shared" off removes their access immediately, including any open live view.
- **US15 Lose access:** If my access to a repo is removed on GitHub (I leave the org, the repo is removed from the App installation, or I revoke the App), my sessions for that repo disappear from my list within 5 minutes, and their URLs return "Not found". They come back if access returns. I can still delete them from Settings → "Sessions I can no longer open".

## Authentication (D13)

aHoy is registered as a **GitHub App** with:
- **Repository permissions:** `Contents: read`, `Metadata: read`. Nothing else, and no write permission of any kind.
- **Account permissions:** none.
- **User authorization:** "Request user authorization (OAuth) during installation" on, and **expiring user tokens** on.
- **Webhook events:** `installation`, `installation_repositories`, `github_app_authorization`.

**Sign-in flow** (GitHub's web application flow for GitHub Apps):
1. `GET /auth/github/login` creates a random `state` and a PKCE `code_verifier`, stores both in a short-lived (10 min), signed, HttpOnly pre-auth cookie, and redirects to `https://github.com/login/oauth/authorize` with `client_id`, `redirect_uri`, `state` and the S256 `code_challenge`.
2. `GET /auth/github/callback?code&state` checks `state` against the cookie (constant-time), exchanges `code` + `code_verifier` for a **user access token** (expires after 8 h) and a **refresh token**, then calls `GET /user` to read the GitHub user id and login.
   - **Install redirect:** because user authorization is requested during installation, GitHub also sends users here straight from the install page, with `installation_id` and `setup_action` but **no `state`** we issued. In that case the backend discards the `code` (it cannot be trusted without our `state`) and redirects to `/auth/github/login`, which completes silently because the user has just authorized the App. Any other request without a valid `state` gets 400.
3. The backend upserts the `User` (keyed by the **numeric GitHub id**, never the login, because logins can be renamed), stores the tokens **encrypted** (below), creates an `AuthSession`, sets the session cookie, deletes the pre-auth cookie, and redirects to `/`.
4. When the user token is within 5 minutes of expiry, the backend refreshes it before using it. **GitHub refresh tokens are single-use and rotate**, so refresh runs under a per-user `asyncio.Lock` (enough for one instance): take the lock, re-read the token row, refresh only if it is still near expiry, and save the new access and refresh tokens in one transaction. If refresh fails (revoked or expired), the AuthSession is ended and the user must sign in again.

**Mock sign-in (dev and test only):** with `--github mock`, `GET /auth/mock/login?user=<alice|bob|mallory>` signs in that fixture user through the same cookie code path. The route does not exist unless `AHOY_ENV` is `dev` or `test` **and** `--github mock` is set.

**Sessions (aHoy's login sessions, not knowledge-tree sessions):**
- Cookie `__Host-ahoy_sid`: 256-bit random value, `Secure`, `HttpOnly`, `SameSite=Lax`, `Path=/`, no `Domain`.
- Only the **SHA-256 hash** of the value is stored, in `auth_sessions`. A database leak does not yield usable cookies.
- Idle timeout 7 days, absolute lifetime 30 days. A new value is issued at every sign-in (no session fixation).
- **Dev exception:** with `AHOY_ENV=dev` or `test` over plain http, the cookie is named `ahoy_sid` and drops `Secure` (and therefore the `__Host-` prefix). `AHOY_ENV=prod` refuses to start unless `APP_ORIGIN` is `https://`.
- `POST /auth/logout` deletes the row and clears the cookie.

**Token storage:**
- GitHub user access and refresh tokens are encrypted with AES-256-GCM using `TOKEN_ENCRYPTION_KEY` (server secret), with the user id as associated data. They are decrypted only in memory, only when calling GitHub.
- **Installation tokens** (1 h lifetime) are never stored. They are minted on demand with the App's private key and **narrowed to one repository and `contents: read`**.
- No GitHub token ever reaches the browser, the sandbox, the model context, node data or logs. A log filter redacts anything matching `gh[pousr]_[A-Za-z0-9_]+` and `ghu_…`/`ghr_…`.

**CSRF and browser hardening:**
- Every state-changing request (`POST`, `PUT`, `DELETE`) must carry an `Origin` header equal to `APP_ORIGIN` **and** the header `X-Ahoy-CSRF: 1`. Otherwise it is rejected with 403. (`SameSite=Lax` plus a custom header that cross-site forms cannot send.)
- The webhook endpoint is the only exception; it is authenticated by signature instead (below).
- Response headers on every page: `Content-Security-Policy: default-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self' https://github.com`, `Strict-Transport-Security`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: same-origin`.
- **Model output and repo content are untrusted.** Markdown is rendered with `react-markdown` **without raw HTML**, links get `rel="noopener noreferrer nofollow"`, and the CSP blocks remote images, so a prompt-injected waypoint cannot run script or beacon data out.

## Authorization (D14)

One function decides every access. No route checks ownership on its own.

```python
async def authorize(user: User, session: Session, action: Action) -> None:
    """Raise NotFound or Forbidden. Never returns partial access."""
```

| Action | Owner | Signed-in user, session **shared** | Signed-in user, session not shared | Signed out |
|---|---|---|---|---|
| List in "My sessions" | ✓ | — | — | 401 |
| View tree, nodes, waypoints, tool output, claims, coverage | ✓ | ✓ | 404 | 401 |
| Read code (`/files`) for that session | ✓ | ✓ | 404 | 401 |
| Subscribe to step events (SSE) | ✓ | ✓ | 404 | 401 |
| Steer, Allow blocked…, submit the intake, retry Intake or Overview | ✓ | 403 | 404 | 401 |
| Toggle sharing | ✓ | 403 | 404 | 401 |
| Delete session | ✓ (no repo check) | 403 | 404 | 401 |

The table is for **repo sessions**; document sessions follow the rules at the end of this section.

**Every ✓ except owner delete also requires current repo access**, checked for the **acting user** in two parts, cached together per `(user_id, repo_id, installation_id)` for 5 minutes:
1. **User can read it:** `GET /repositories/{repo_id}` with **their own** user token returns 200. Using the numeric id survives renames and transfers (a name-based call would get a 301). A GitHub App user token only sees private repos that both the user can access and the App is installed on.
2. **The App can still read it:** the installation recorded on the session can still mint a token for that repo (installation not deleted or suspended, repo not removed from it).

For **public** repos, part 1 is true for every GitHub user, so a shared session on a public repo can be viewed by any signed-in user. That matches GitHub's own access and is intended. Part 2 still hides it when the repo leaves the installation.

Webhooks (below) drop cached results early. Owners can always delete their own sessions, even after losing repo access (US15).

Rules:
- **404, not 403, for sessions the user may not see**, so session ids reveal nothing. A non-owner of a shared session is checked for repo access first; without it every action is 404, with it write actions are 403.
- Session ids are random UUIDv4s; sharing never relies on a secret URL.
- The owner losing repo access is treated the same as any other user losing it (US15): the session is hidden, not deleted. It reappears if access returns.
- Settings (mode, allowlist, model) belong to the user and affect only their own steps.
- **Live views:** an SSE subscription is authorized at connect, re-checked against GitHub **without the cache** every 60 s, and closed at once (in-process) when the owner turns sharing off or deletes the session.
- Every `/api/*` route returns 401 without a valid cookie, and every state-changing route enforces the CSRF rule; a test enumerates all routes to prove both.
- A step always runs with the **session owner's** policy and the repo's installation token, never a viewer's.

**Document sessions (D14):**
- Every action is owner-only. Any other signed-in user gets **404** on every route, as for an unshared session.
- There is no repo check (there is no repo), so the owner never loses access through GitHub.
- `PUT /sharing` returns **422** `sharing_not_supported` for the owner.
- The document routes (`/intake`, `/claims`, `/document`, `/coverage`) go through `authorize` like every other session route.

The sign-in flow is the same for everyone. A user who has never installed the GitHub App can still create Link and Upload sessions.

## API

All `/api/*` rules from the core apply (cookie, `authorize`, CSRF).

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/auth/github/login` | Start sign-in (redirect to GitHub) |
| `GET` | `/auth/github/callback` | Finish sign-in, set cookie (or bounce an install redirect to login) |
| `GET` | `/auth/mock/login?user=` | Dev/test only, with `--github mock` |
| `POST` | `/auth/logout` | End this login session |
| `GET` | `/api/me` | Current user: id, login, avatar, private-repo notice ack, quota (`steps_left_today`, `running_steps`, `max_running_steps`, `sessions`, `max_sessions`) |
| `DELETE` | `/api/me` | Delete account (`{confirm_login}`, case-insensitive; mismatch 400) |
| `GET` | `/api/me/inaccessible-sessions` | Own sessions hidden by lost repo access (id, repo name, created), for deletion only |
| `PUT` | `/api/sessions/{id}/sharing` | `{shared: bool}` (owner only). 422 `sharing_not_supported` for document sessions |

## UI

- **Sign-in page:** the aHoy name, one "Sign in with GitHub" button, and one sentence on what aHoy reads (code from repos you choose, and pages or PDFs you give it) and where it goes (Google Gemini).

## Tests

- **Backend unit tests (pytest):**
  - `authorize`: every cell of the authorization table, including "owner lost repo access"
  - Cookie handling: flags, hash-only storage, idle and absolute expiry, rotation at sign-in
  - OAuth callback: wrong `state`, missing PKCE verifier, replayed `code`, install redirect without `state` bounces to login
  - Token refresh: two concurrent requests near expiry cause exactly one refresh, and both succeed
  - Token crypto: round-trip, wrong associated data fails, no plaintext in the DB row
  - Log redaction of token patterns
- **Backend integration tests (pytest, mock provider, `--github mock` / `respx`, real Postgres, `httpx.AsyncClient`):**
  - **Authz sweep:** for every route that takes a session or step id, user B gets 404 on user A's unshared session, 403 on steer/share/delete of a shared one, and 404 on every route of a document session; sharing a document session gets 422. **Every** `/api/*` route returns 401 when signed out, and **every** state-changing route returns 403 cross-origin or without `X-Ahoy-CSRF`
  - Revoking repo access (mock GitHub, frozen clock) hides the session once the 5-min TTL passes and not before; the `installation_repositories.removed` webhook hides it immediately
  - Turning sharing off closes a viewer's open SSE stream immediately
