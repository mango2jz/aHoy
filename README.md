# aHoy

A steerable agent harness. You are the captain: pick a source (today a GitHub repo; web pages, papers and PDFs via Link and Upload are planned in v6 / Phase 8), hold the mouse on a graph node to open the steering wheel, and steer an LLM through it. Every explanation becomes a node in a branchable tree, and every tool call is a dot on the route.

Backend: FastAPI in `backend/`. Frontend: React + TypeScript in `frontend/`. The spec is [SPEC.md](SPEC.md) (slices in `spec/`), the UI rules are [DESIGN.md](DESIGN.md), and production deployment is [deploy/README.md](deploy/README.md).

## Prerequisites

- Python 3.12+ and [uv](https://docs.astral.sh/uv/)
- Node 22+ and npm
- Docker (the per-step sandbox and the dev database)
- PostgreSQL 16, with the roles and databases from `deploy/db/bootstrap.sh`
- Optional: ripgrep (faster `search`)

## Setup

1. **Database.** Easiest is Docker Compose, which runs `deploy/db/bootstrap.sh` on a fresh volume. It sets the roles' passwords from `AHOY_OWNER_PASSWORD` and `AHOY_APP_PASSWORD`, defaulting to `ahoy_owner_dev` and `ahoy_app_dev`:
   ```sh
   docker compose up -d postgres
   ```
   Against your own Postgres 16, run the script as an admin with `PGHOST`, `PGPORT`, `PGUSER`, `PGPASSWORD`, `AHOY_OWNER_PASSWORD` and `AHOY_APP_PASSWORD` set: `bash deploy/db/bootstrap.sh`. It is safe to re-run.
   Your `.env` `MIGRATION_DATABASE_URL` (user `ahoy_owner`) and `DATABASE_URL` (user `ahoy_app`) must use those same passwords.
2. **Register a dev GitHub App** (GitHub, Settings, Developer settings, GitHub Apps, New):
   - Repository permissions: **Contents: read** and **Metadata: read**. Nothing else; aHoy never writes to GitHub.
   - Callback URL: `http://127.0.0.1:5173/auth/github/callback` (your `APP_ORIGIN` plus `/auth/github/callback`). Turn on "Request user authorization (OAuth) during installation" and "Expiring user tokens". No account permissions.
   - Webhook: active, URL `<APP_ORIGIN>/webhooks/github` (needs a public tunnel in dev), with a secret. Events: `installation`, `installation_repositories`, `github_app_authorization`.
   - Generate a private key (`.pem`) and a client secret.
3. **`.env`.** Copy `.env.example` to `.env` in the repo root and fill it in. It lists every variable by name with comments: Gemini key, the GitHub App id, slug, client id and secret, private key (or key file), webhook secret, `TOKEN_ENCRYPTION_KEY`, the database URLs and passwords, `APP_ORIGIN`, `AHOY_ENV=dev`. Never commit values.
4. **Install and migrate:**
   ```sh
   cd backend && uv sync && uv run alembic upgrade head
   cd ../frontend && npm ci
   docker build -t ahoy-sandbox:local runner/      # from the repo root; the sandbox image
   ```

## Run

Three processes from the repo root (dev, two origins behind Vite's proxy):

```sh
cd backend && uv run ahoy-runner                                   # sandbox runner (Docker)
cd backend && uv run ahoy serve                                    # API on 127.0.0.1:4317
cd frontend && npm run dev                                         # UI on http://127.0.0.1:5173
```

Open `http://127.0.0.1:5173`. For one origin (the API serves the built UI), run `cd frontend && npm run build`, then `cd backend && uv run ahoy serve`.

`ahoy serve` flags: `--port` (4317), `--host`, `--reload`, `--provider gemini|mock` (default gemini), `--github real|mock` (default real). Mock provider and mock GitHub (plus mock sign-in, dev/test only) need no keys: `uv run ahoy serve --provider mock --github mock`.

## Commands

| What | Command |
|---|---|
| Backend checks | `cd backend && uv run pytest && uv run ruff check . && uv run ruff format --check . && uv run mypy src` |
| Backend coverage (as CI) | `cd backend && uv run pytest --cov=ahoy --cov-branch --cov-fail-under=85` |
| Sandbox tests (need Docker, gVisor in CI) | `cd backend && uv run pytest tests/test_sandbox.py -m sandbox` |
| Frontend checks | `cd frontend && npm test && npm run typecheck && npm run lint && npm run format:check` |
| Generated API types | `cd frontend && npm run gen:types` (`gen:types:check` in CI) |
| E2E (Playwright, mock provider and GitHub) | `cd frontend && npm run test:e2e:install && npm run test:e2e` |
| Secret-leak scan of the E2E run | `cd backend && AHOY_REQUIRE_SCAN=1 uv run pytest tests/test_secret_scan.py` |
| Model evals | `cd backend && uv run ahoy-eval --model mock` (or `--model gemini/<model id>`, needs `GEMINI_API_KEY`; `--out report.json`) |
| Sandbox runner | `cd backend && uv run ahoy-runner [--socket PATH]` |

E2E needs Postgres, Docker and the sandbox image; it creates its own `ahoy_e2e` database. Automated tests never call real Gemini or real GitHub.

## Command modes

A per-user setting, separate from the steering wheel. It applies to repo sessions (the only kind today).

| Mode | What it allows |
|---|---|
| Read-only | No shell. Only `list_dir`, `read_file` and `search`. |
| Safe (default) | Allowlisted commands run in the sandbox. Anything else is blocked, logged, and the step continues. |
| Auto | Every command runs in the sandbox with no gate, on a throw-away copy of the repo. Shown in red with a triangle. |

In every mode commands run in a per-step container with no network, an empty environment and a read-only repo mount. Because there is no network, Auto cannot install dependencies.

## Sharing

The owner of a session steers. People the session is shared with can only read it. For repo sessions everyone must currently have GitHub read access to the repo; aHoy re-checks it at least every 5 minutes, and webhooks make revocation faster. A session you cannot see returns 404. (Planned with document sessions in Phase 8: they will be owner-only.)

## Privacy

- Code and text the model reads are sent to Google Gemini. Do not open a source you may not send there.
- Files matching `.env*`, `*.pem`, `*.key` and `id_*` are removed from every snapshot, and tools and the shell gate refuse them by name. Git history is not filtered, so a secret committed in the past can still be read.
- Secrets (Gemini key, GitHub App key and secrets, `TOKEN_ENCRYPTION_KEY`) live only in the backend environment. They never reach the browser, the sandbox, the model, logs or the database in plaintext; GitHub user tokens are stored AES-GCM encrypted.
- The model has no network tool. (Planned with Link sessions in Phase 8: a URL will be fetched once, at session creation.)
