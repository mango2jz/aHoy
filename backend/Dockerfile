# The aHoy app image: API + built frontend on one port. Build from the repo root:
#   docker build -f backend/Dockerfile -t ahoy-app .
# No secrets are baked in: every setting comes from the environment at run time.

# --- 1. frontend: frontend/dist ---------------------------------------------------------
FROM node:22-trixie-slim AS frontend
WORKDIR /build/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

# --- 2. backend deps + code -------------------------------------------------------------
FROM python:3.13-slim-trixie AS app
COPY --from=ghcr.io/astral-sh/uv:0.11.6 /uv /usr/local/bin/uv
ENV UV_LINK_MODE=copy UV_COMPILE_BYTECODE=1 UV_PYTHON_DOWNLOADS=never

WORKDIR /app/backend
COPY backend/pyproject.toml backend/uv.lock ./
# Locked, no dev group; the project itself is installed after the code is copied.
RUN uv sync --frozen --no-dev --no-install-project
COPY backend/src ./src
COPY backend/alembic.ini ./
COPY backend/alembic ./alembic
RUN uv sync --frozen --no-dev
COPY --from=frontend /build/frontend/dist /app/frontend/dist

# Non-root. The uid is fixed so a host runner socket and REPO_CACHE_DIR can be owned by it.
RUN useradd --system --uid 10001 --no-create-home --shell /usr/sbin/nologin ahoy \
    && mkdir -p /var/lib/ahoy && chown ahoy /var/lib/ahoy
USER 10001:10001

ENV PATH="/app/backend/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    FRONTEND_DIST_DIR=/app/frontend/dist \
    REPO_CACHE_DIR=/var/lib/ahoy/repo-cache
# Listens on the internal network only; the TLS proxy (deploy/Caddyfile) is the public side.
EXPOSE 4317
CMD ["ahoy", "serve", "--host", "0.0.0.0", "--port", "4317"]
