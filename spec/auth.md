# Spec slice: Auth — sign-in, login sessions, authorization, sharing

Part of [SPEC.md](../SPEC.md) (v6.3). Read the core first. This slice holds GitHub and Google sign-in, account linking, cookies, CSRF, `authorize()`, sharing and account deletion.
Decisions: D13, D14 · Plan: [tasks/auth.md](../tasks/auth.md), [tasks/identity.md](../tasks/identity.md) · Often read with: [github.md](github.md) (repo access checks)

## User stories

- **US11 Sign in:** I open `https://<ahoy-host>/` and click "Sign in with GitHub". GitHub asks me to authorize aHoy, then I land on my session list. aHoy never asks me for a password.
- **US11b Sign in with Google:** I choose my Google account and land on my session list. I can open Link and Upload sessions right away. I connect GitHub when I want to open a repo.
- **US13 Sign out and delete:** "Sign out" ends my session on this device. "Delete my account" removes all my sessions, nodes, tokens and settings from aHoy after I type my GitHub login or, if I have no GitHub login, my Google email.
- **US14 Share view-only:** In a session's menu I switch "Shared" on. aHoy shows the session URL with a Copy button. Anyone who signs in **and** can read that repo on GitHub can open the URL and see the tree, read waypoints and open code. They see a "View only" badge and no wheel. Switching "Shared" off removes their access immediately, including any open live view.
- **US15 Lose access:** If my access to a repo is removed on GitHub (I leave the org, the repo is removed from the App installation, or I revoke the App), my sessions for that repo disappear from my list within 5 minutes, and their URLs return "Not found". They come back if access returns. If GitHub is connected, I can delete inaccessible sessions from Settings → "Sessions I can no longer open". If I need to reconnect GitHub, aHoy hides those sessions and tells me how to reconnect.
- **US16 Link an account:** In Settings I connect the other provider. aHoy names the account it will attach. I confirm or cancel.

## Authentication (D13)

GitHub and Google identify the user. Only GitHub authorizes repo access.

aHoy is registered as a **GitHub App** with:
- **Repository permissions:** `Contents: read`, `Metadata: read`. Nothing else, and no write permission of any kind.
- **Account permissions:** none.
- **User authorization:** "Request user authorization (OAuth) during installation" on, and **expiring user tokens** on.
- **Webhook events:** `installation`, `installation_repositories`, `github_app_authorization`.

**Sign-in flow** (GitHub's web application flow for GitHub Apps):
1. `GET /auth/github/login` creates a random `state` and a PKCE `code_verifier`, stores both in a short-lived (10 min), signed, HttpOnly pre-auth cookie bound to GitHub, and redirects to `https://github.com/login/oauth/authorize` with `client_id`, `redirect_uri`, `state` and the S256 `code_challenge`.
2. `GET /auth/github/callback?code&state` checks `state` against the cookie (constant-time), exchanges `code` + `code_verifier` for a **user access token** (expires after 8 h) and a **refresh token**, then calls `GET /user` to read the GitHub user id and login.
   - **Install redirect:** because user authorization is requested during installation, GitHub also sends users here straight from the install page, with `installation_id` and `setup_action` but **no `state`** we issued. The backend discards the code. Signed-out users bounce to `/auth/github/login`, which completes silently after App authorization. With a signed-in user who needs to connect or reconnect GitHub, the bounce goes to Settings as described below. Other requests without valid `state` get 400.
3. The backend upserts the `User` (keyed by the **numeric GitHub id**, never the login, because logins can be renamed), stores the tokens **encrypted** (below), creates an `AuthSession`, sets the session cookie, deletes the pre-auth cookie, and redirects to `/`.
4. When the user token is within 5 minutes of expiry, the backend refreshes it before using it. **GitHub refresh tokens are single-use and rotate**, so refresh runs under a per-user `asyncio.Lock` (enough for one instance): take the lock, re-read the token row, refresh only if it is still near expiry, and save the new access and refresh tokens in one transaction.

**Google OIDC sign-in:**
1. `GET /auth/google/login` creates random state, a PKCE verifier and a nonce in the pre-auth cookie. It redirects to `https://accounts.google.com/o/oauth2/v2/auth` with `scope=openid email`, `prompt=select_account` and S256.
2. `GET /auth/google/callback` compares state in constant time and exchanges the code and verifier at `https://oauth2.googleapis.com/token`. Verify the ID token with PyJWT and pin RS256. Use the `kid` from the token to select a key from `https://www.googleapis.com/oauth2/v3/certs`. Cache keys per `Cache-Control` for at most 24 h. On an unknown key, refetch once. If the JWKS fetch fails, return 503.
3. Require issuer `https://accounts.google.com` or `accounts.google.com`, audience equal to `GOOGLE_CLIENT_ID`, and the same value in `azp` when present. Validate `exp` and `iat` with 60 s leeway. The nonce must match the cookie and `email_verified` must be true. Require nonempty `sub` and `email`. An invalid ID token returns 400 without a user write or session cookie.
4. Upsert by `google_sub` and refresh `google_email`. Keep no Google picture or display name. Discard Google tokens after verification. Start an aHoy session with the same cookie as GitHub sign-in, clear the pre-auth cookie and redirect to `/`. For a Google-only user there is no GitHub token row and `avatar_url` is null.

**Pre-auth cookie:** both providers use a versioned payload with `v`, `provider`, `state`, `verifier`, Google `nonce`, `intent` and `link_user_id` for a link. A missing intent means login. Reject legacy two-element cookies, a provider mismatch or missing required fields. Starting a new flow replaces the previous cookie.

**Provider configuration:** Google is enabled when both `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET` are set. Production refuses a partial configuration. Disabled Google auth routes return 404. `GET /auth/providers` needs no session and is cached for 300 s. If it fails, including a 429 from the `/auth/*` rate limit, show only the GitHub sign-in button.

**Mock sign-in and authorize (dev and test only):** with the matching `--github mock` or `--google mock` flag, `GET /auth/mock/login?user=&provider=` signs in a fixture user through the same session path. The provider defaults to GitHub. A mock link's authorize URL uses `/auth/mock/authorize`, which issues a mock code and redirects to the real callback. The code is bound to the starting flow’s S256 challenge and, for Google, its nonce. MockGoogle includes that nonce in the signed ID token.

**Sessions (aHoy's login sessions, not knowledge-tree sessions):**
- Cookie `__Host-ahoy_sid`: 256-bit random value, `Secure`, `HttpOnly`, `SameSite=Lax`, `Path=/`, no `Domain`.
- Only the **SHA-256 hash** of the value is stored, in `auth_sessions`. A database leak does not yield usable cookies.
- Idle timeout 7 days, absolute lifetime 30 days. A new value is issued at every sign-in (no session fixation). A Google account disabled after sign-in can keep its aHoy session until these limits apply. aHoy discards Google tokens and has no continuous Google account check. Account deletion ends all aHoy sessions.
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

### GitHub connection and token loss

`/api/me` derives three GitHub states:
- **`linked`:** the user has a GitHub id and decryptable tokens with an unexpired refresh token.
- **`reconnect`:** the user has a GitHub id but lacks usable tokens.
- **`none`:** the user has no GitHub id.

GitHub-only users check their token when a request needs sign-in. Users with Google skip this per-request refresh. Repo operations check their GitHub token when needed. Users with no GitHub id make no GitHub calls.

On any unusable-token path, including the read before the refresh lock, delete the token row and invalidate both the repo access and repo list caches. A GitHub outage during refresh still returns 503. For token loss, read `google_sub` under a user row lock (`FOR UPDATE`). In the same transaction, delete all login sessions if the user is GitHub-only. Return 401 with a clear-cookie header even if a concurrent request already removed the sessions. Link confirm takes the same row lock, so the result follows the order of the commits. Users who have linked Google keep their aHoy sessions and lose repo access.

Without a usable GitHub token, repo session checks deny access, repo sessions are omitted from the session list, and `GET /api/repos` returns `{github, repos: []}` with `github` set to `none` or `reconnect`. Repo creation returns 409 `github_not_linked` before the repo access check. In `reconnect`, the inaccessible-sessions list omits repo sessions. Settings and Home show “Reconnect GitHub to see your repo sessions”. The [revocation webhook](github.md) follows the same sign-out split.

### Link an identity

1. A signed-in user starts with `POST /auth/github/link` or `POST /auth/google/link`, with CSRF checks. The pre-auth cookie binds the link intent to the provider and current user id. The browser navigates to the returned `authorize_url`. Google prompts the user to choose an account.
2. The callback verifies the provider identity as for sign-in. The session user must match the pre-auth user id or the callback returns 400. For a new identity the callback makes no DB change. It keeps the pending link and any GitHub tokens in server memory for 10 min, sets a signed HttpOnly cookie containing the random link id, then redirects to `/settings/link`. Restarting the server cancels a pending link. The cookie is `__Secure-ahoy_link` in production and `ahoy_link` in dev/test. It uses `SameSite=Lax`, `Path=/auth/link`, no `Domain` and `Secure` in production. Clear it with the same name and path.
3. The screen reads `GET /auth/link/pending` and shows “Link GitHub @login to this aHoy account?” or the corresponding Google prompt with the email. **Confirm** checks CSRF and returns 400 if the pending link belongs to a different user. It consumes the entry and locks the user row. The set-once identity update and GitHub token save commit in one transaction. A token save failure rolls back the identity. After commit, rotate the session cookie, invalidate both GitHub caches, clear the link cookie and log `identity_linked`. **Cancel** checks CSRF, removes the pending entry and clears the link cookie.
4. An identity already held by another user gives `account_in_use`. An attempt to replace an assigned identity gives `link_conflict`. Both show a failure page and leave the account unchanged. Linking never matches by email. Unlink and account merge are out of scope.

**Reconnect:** use the GitHub link path. If GitHub returns the current `github_id`, the callback saves tokens and returns to Settings without a confirm screen. A different GitHub id goes to confirmation and returns `link_conflict` on Confirm.

**Install bounce:** a first-time Connect can also install the GitHub App. GitHub returns with `setup_action` and no `state`. Send the signed-in user who needs to connect or reconnect to `/settings?connect=github`, where focus is on the GitHub action. The user clicks Connect a second time to start the explicit link. A direct `GET /auth/github/login` while such a user is signed in goes to the same page. Neither redirect attaches an identity or switches accounts.

**Logs:** `sign_in`, `identity_linked`, `link_refused` and `id_token_rejected` record a user id where available and the applicable provider or reason. Redact Google secret and token patterns, JWTs (including unsigned JWTs), and both link cookie names. Keep provider tokens and email out of logs.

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

A shared session on a **public** repo can be viewed by a signed-in user with a usable GitHub token while the App can still read the repo. Google-only users get 404 on repo access checks, even for shared public repos.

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

Any signed-in user can create Link and Upload sessions, including Google-only users and users who have never installed the GitHub App.

## API

All `/api/*` rules from the core apply (cookie, `authorize`, CSRF).

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/auth/github/login` | Redirect to GitHub, or to Settings for a signed-in user who needs to connect GitHub |
| `GET` | `/auth/github/callback` | Finish sign-in, link or reconnect. Handle the install bounce |
| `GET` | `/auth/google/login` | Start Google OIDC sign-in. 404 when disabled |
| `GET` | `/auth/google/callback` | Verify the ID token and finish sign-in or prepare a link. 404 when disabled |
| `GET` | `/auth/providers` | Public. `{github: true, google: bool}` |
| `POST` | `/auth/{github,google}/link` | Start a link. Signed-in and CSRF protected. Returns `{authorize_url}` |
| `GET` | `/auth/link/pending` | Signed-in. Returns `{provider, display}`. Unknown or expired link gets 400, another user’s pending link gets 404 |
| `POST` | `/auth/link/confirm` | Confirm a pending link. Signed-in and CSRF protected |
| `POST` | `/auth/link/cancel` | Cancel a pending link. Signed-in and CSRF protected |
| `GET` | `/auth/mock/login?user=&provider=` | Dev/test only, with the matching mock flag |
| `GET` | `/auth/mock/authorize?provider=&user=&state=` | Dev/test only, with the matching mock flag. Redirect to the real callback |
| `POST` | `/auth/logout` | End this login session |
| `GET` | `/api/me` | Current user: id, `login` (handle: GitHub login or Google email), nullable `avatar_url`, `github` (`linked`, `reconnect`, `none`), `google` (bool), nullable `google_email` visible only to the current user, private-repo notice ack, quota (`steps_left_today`, `running_steps`, `max_running_steps`, `sessions`, `max_sessions`) |
| `DELETE` | `/api/me` | Delete account (`{confirm_login}` must match the handle case-insensitively, mismatch 400) |
| `GET` | `/api/me/inaccessible-sessions` | Own sessions hidden by lost repo access (id, repo name, created), for deletion only. Omit repo sessions during reconnect |
| `PUT` | `/api/sessions/{id}/sharing` | `{shared: bool}` (owner only). 422 `sharing_not_supported` for document sessions |

Session responses carry `is_owner`. The owner label is the GitHub login for repo sessions and “You” for document sessions. Session responses never contain a Google email.

## UI

- **Sign-in page:** the aHoy name, “Sign in with GitHub” and Google’s official “Sign in with Google” button when enabled. Say what aHoy reads and that it sends context to Google Gemini.
- **Settings:** Connected accounts shows GitHub as Linked, Reconnect or Connect, and Google as Linked or Connect. Use the separate confirm screen for new links. Show the avatar as the handle's initial; the CSP blocks remote avatar images. In the delete-account field, ask for the exact handle (the GitHub login, or the Google email for a Google-only user).
- **New session:** if GitHub is not linked, start on Link and disable Repo with “Connect GitHub to open repos”. The disabled tab is skipped by arrow keys and cannot receive focus.

## Tests

- **Backend unit tests (pytest):**
  - `authorize`: every cell of the authorization table, including "owner lost repo access"
  - Cookie handling: flags, hash-only storage, idle and absolute expiry, rotation at sign-in
  - OAuth callback: wrong `state`, missing PKCE verifier, replayed `code`, install redirect without `state` bounces to login
  - Token refresh: two concurrent requests near expiry cause exactly one refresh, and both succeed
  - Token crypto: round-trip, wrong associated data fails, no plaintext in the DB row
  - Google ID tokens: wrong issuer, audience or authorized party, expiry or future issue time, bad signature, `none` or HS256, wrong nonce, unverified email, missing or empty subject or email, and unknown key after one refetch. All get 400 without a user write or session cookie. JWKS failure gets 503.
  - Pre-auth: tampering, old format, provider mismatch in both directions, missing intent defaults to login, missing cookie or state, code replay and flow replacement across tabs.
  - Pending links: cookie attributes and clearing in prod, tampering, expiry, unknown id, cancellation and ownership.
  - Log redaction of GitHub and Google token patterns, JWTs and link cookies. Logs carry no email.
- **Backend integration tests (pytest, mock provider, `--github mock` / `respx`, real Postgres, `httpx.AsyncClient`):**
  - **Authz sweep:** for every route that takes a session or step id, user B gets 404 on user A's unshared session, 403 on steer/share/delete of a shared one, and 404 on every route of a document session; sharing a document session gets 422. **Every** `/api/*` route returns 401 when signed out, and **every** state-changing route returns 403 cross-origin or without `X-Ahoy-CSRF`
  - Revoking repo access (mock GitHub, frozen clock) hides the session once the 5-min TTL passes and not before; the `installation_repositories.removed` webhook hides it immediately
  - Turning sharing off closes a viewer's open SSE stream immediately
  - Google-only sign-in and both document sources reach a waypoint with zero GitHub calls. Repo list is empty and repo create is 409. The sweep checks another user's shared public repo (fixture 7002), private repo and document sessions. Every session-scoped entry gives 404 for the Google-only user.
  - Both link directions, occupied identities, no write before Confirm, token-save rollback, cookie rotation, and 403 without CSRF. New link routes give 401 when signed out. Mock authorize exercises the real callbacks, including wrong verifier and wrong Google nonce.
  - Race tests cover both commit orders of GitHub sign-in versus link, both orders of link versus token-loss sign-out, and two concurrent GitHub-only token failures that both return 401.
  - Token loss and webhook revocation preserve linked users’ Google sign-in and invalidate both GitHub caches. Test 401 and a cleared cookie for GitHub-only users, immediate repo denial for linked users, and SSE closure at the next 60 s re-check. Test reconnect with the same and different GitHub ids, plus the install-bounce and signed-in GitHub login redirects.
  - Account deletion purges Google-only and linked users. Skip grant revocation without GitHub tokens. Test provider discovery without a cookie and prod config rejection for a partial pair or a mock flag.
- **E2E:** with mock providers, Google sign-in reaches an Upload waypoint with Repo disabled. Linking GitHub through mock authorize and Confirm makes the fixture repo appear.
