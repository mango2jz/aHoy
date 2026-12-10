# Deploying aHoy on one Linux VM

Layout: Caddy (TLS, public) -> app container (API + built UI on one origin) -> managed Postgres.
The sandbox runner is a host process that drives Docker + gVisor; the app talks to it over a Unix
socket. Single backend instance only (step events are fanned out in-process). Commands run from
the repo root unless noted. Setting names only below; values live in your secret store.

## 1. Docker and gVisor

Install Docker Engine from Docker's apt repo, then gVisor (the install CI uses; pick a release
from gvisor.dev, `20261102.0` is what `.github/workflows/ci.yml` pins):

```sh
url="https://storage.googleapis.com/gvisor/releases/release/20261102.0/$(uname -m)"
wget -q "$url/gvisor.tar.zstd" "$url/gvisor.tar.zstd.sha512" && sha512sum -c gvisor.tar.zstd.sha512
sudo tar --zstd -xf gvisor.tar.zstd -C /usr/local/bin
sudo /usr/local/bin/runsc install && sudo systemctl reload docker
docker run --rm --runtime=runsc hello-world        # smoke test
```

## 2. Images

```sh
docker build -t ahoy-sandbox:local runner/                              # per-step sandbox
docker build -f backend/Dockerfile -t ahoy-app .                        # app + frontend/dist
docker build -f deploy/caddy/Dockerfile -t ahoy-caddy deploy/           # Caddy + rate limit
```

`ahoy-caddy` is Caddy 2.11.9 built with xcaddy and `mholt/caddy-ratelimit` at a pinned commit
(see `deploy/caddy/Dockerfile`). The app image holds no secrets; it runs as uid 10001.

## 3. Host user, shared paths, runner

The runner and the app must see the same absolute `REPO_CACHE_DIR` (Docker resolves bind
mounts on the host), and the runner socket must be readable by the app's uid. Use uid 10001 for
both:

```sh
sudo useradd --system --uid 10001 --home-dir /var/lib/ahoy --shell /usr/sbin/nologin ahoy
sudo usermod -aG docker ahoy      # the runner drives the docker CLI; this is root-equivalent
sudo install -d -o ahoy -m 0755 /var/lib/ahoy/repo-cache /run/ahoy
```

Run `ahoy-runner` on the host as `ahoy` (install the backend there with
`cd backend && uv sync --frozen --no-dev`, then `uv run ahoy-runner`) with this environment:
`AHOY_ENV=prod`, `RUNNER_SOCKET=/run/ahoy/runner.sock`, `REPO_CACHE_DIR=/var/lib/ahoy/repo-cache`,
`AHOY_SANDBOX_RUNTIME=runsc` (prod refuses `runc`), `AHOY_SANDBOX_IMAGE` if you do not use
`ahoy-sandbox:local`. Keep it running under systemd. The app container must never mount the
Docker socket.

## 4. Database

Run once as a Postgres admin (needs `CREATEROLE` and `CREATEDB`), with `PGHOST`, `PGPORT`,
`PGUSER`, `PGPASSWORD` set and `AHOY_OWNER_PASSWORD` / `AHOY_APP_PASSWORD` exported:

```sh
bash deploy/db/bootstrap.sh
```

Then migrate as `ahoy_owner` (`MIGRATION_DATABASE_URL`, an `postgresql+asyncpg://` URL), using the
app image, which carries Alembic:

```sh
docker run --rm --env-file /etc/ahoy/app.env ahoy-app alembic upgrade head
```

Repeat after every deploy that adds a migration. The running app uses only `DATABASE_URL`
(`ahoy_app`).

## 5. App and Caddy

```sh
docker network create --subnet 172.30.0.0/24 ahoy
docker run -d --name ahoy-app --restart unless-stopped --network ahoy --user 10001:10001 \
  --env-file /etc/ahoy/app.env \
  -v /var/lib/ahoy/repo-cache:/var/lib/ahoy/repo-cache -v /run/ahoy:/run/ahoy ahoy-app
docker run -d --name ahoy-caddy --restart unless-stopped --network ahoy --ip 172.30.0.2 \
  -p 80:80 -p 443:443 -e AHOY_DOMAIN=ahoy.example.com -e AHOY_UPSTREAM=ahoy-app:4317 \
  -v ahoy_caddy_data:/data ahoy-caddy
```

`/etc/ahoy/app.env` (root-only, mode 0600) holds the app's settings:

- Secrets: `GEMINI_API_KEY`, `GITHUB_APP_PRIVATE_KEY` (or `GITHUB_APP_PRIVATE_KEY_FILE` plus a
  mounted file), `GITHUB_CLIENT_SECRET`, `GITHUB_WEBHOOK_SECRET`, `TOKEN_ENCRYPTION_KEY`,
  `DATABASE_URL`, `MIGRATION_DATABASE_URL` (migration step only).
- Plain: `AHOY_ENV=prod`, `APP_ORIGIN=https://ahoy.example.com` (no trailing slash; must match the
  GitHub App callback host), `GITHUB_APP_ID`, `GITHUB_APP_SLUG`, `GITHUB_CLIENT_ID`,
  `RUNNER_SOCKET=/run/ahoy/runner.sock`, `REPO_CACHE_DIR=/var/lib/ahoy/repo-cache`
  (the image defaults `REPO_CACHE_DIR` and `FRONTEND_DIST_DIR`; set the first the same as the runner's).
- `TRUSTED_PROXY_IPS=172.30.0.2`, Caddy's address on the `ahoy` network. The app reads
  `X-Forwarded-*` only from that address; without it every request looks like it comes from Caddy.
  Never use `*` (refused in prod).
- Optional tuning: `GEMINI_MODEL`, `ALLOWED_MODELS`, `REPO_CACHE_MAX_GB`, `GIT_HISTORY_DEPTH`,
  `MAX_CONCURRENT_STEPS`, `USER_MAX_RUNNING_STEPS`, `USER_MAX_DAILY_STEPS`, `USER_MAX_SESSIONS`.

Caddy needs `AHOY_DOMAIN` (DNS pointing at the VM, ports 80/443 open) and `AHOY_UPSTREAM`; it
fetches its certificate itself. It sets HSTS (`max-age=63072000; includeSubDomains`, once, also on its own 429/502) and limits
`/auth/*` to 20 requests per minute per client IP (429 beyond). `Caddyfile` changes:
`docker exec ahoy-caddy caddy validate --config /etc/caddy/Caddyfile`, then rebuild.

Check: `curl -si https://ahoy.example.com/api/health` returns JSON and the HSTS header.
