# Caddy with the rate-limit plugin, built with xcaddy. Build from the repo root:
#   docker build -f deploy/caddy/Dockerfile -t ahoy-caddy deploy/
# Pins: Caddy 2.11.9 (builder and runtime image tags match) and
# github.com/mholt/caddy-ratelimit at commit 5625512f (HEAD of master on 2026-12-04; the only
# tag, v0.1.0, predates the current module layout). Bump both deliberately.
ARG CADDY_VERSION=2.11.9
ARG RATELIMIT_COMMIT=5625512f24f6f59d6f64fb3aafe5eecff0b286db

FROM caddy:${CADDY_VERSION}-builder AS build
ARG CADDY_VERSION
ARG RATELIMIT_COMMIT
RUN xcaddy build "v${CADDY_VERSION}" \
    --with "github.com/mholt/caddy-ratelimit@${RATELIMIT_COMMIT}"

FROM caddy:${CADDY_VERSION}
COPY --from=build /usr/bin/caddy /usr/bin/caddy
COPY Caddyfile /etc/caddy/Caddyfile
