"""Serve the built frontend (`frontend/dist`) from the API's origin.

Every real route wins; only GET/HEAD requests that match no route fall through to files.
"""

from __future__ import annotations

from pathlib import Path
from typing import cast

from fastapi import FastAPI, HTTPException, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.responses import FileResponse, Response

from ahoy.config import Settings

# Never answered by index.html: an unknown path under these is a JSON 404, not the SPA.
API_PREFIXES = ("api", "auth", "webhooks", "openapi.json", "docs", "redoc")
# Vite emits content-hashed files here; a missing one is a real 404, never index.html.
HASHED_DIR = "assets"
IMMUTABLE = "public, max-age=31536000, immutable"
NO_CACHE = "no-cache"
SHORT = "public, max-age=3600"  # favicon, fonts: stable names, so not immutable


def default_dist_dir() -> Path:
    return Path(__file__).resolve().parents[3] / "frontend" / "dist"


def with_default_dist(settings: Settings) -> Settings:
    """`ahoy serve`: FRONTEND_DIST_DIR, else <repo>/frontend/dist. Not applied inside
    `create_app`, so tests and library users get an API-only app unless they ask."""
    if not settings.frontend_dist_dir:
        settings.frontend_dist_dir = str(default_dist_dir())
    return settings


def _reserved(path: str) -> bool:
    head = path.split("/", 1)[0]
    return head in API_PREFIXES


def mount_frontend(app: FastAPI, dist: Path) -> bool:
    """Serve `dist` for GET/HEAD requests no route matched. False (API only) without
    `dist/index.html`.

    A 404 handler, not a catch-all route: routes added to the app later (or by tests)
    are never shadowed, and a POST to an unknown path keeps its 405/404 JSON.
    """
    root = dist.resolve()
    index = root / "index.html"
    if not index.is_file():
        return False

    def lookup(path: str) -> Response | None:
        if _reserved(path):
            return None
        if not path or path == "index.html":
            return FileResponse(index, headers={"Cache-Control": NO_CACHE})
        if "\0" in path:
            return None
        try:
            candidate = (root / path).resolve()
            if not candidate.is_relative_to(root):
                return None  # traversal: refused, not the SPA
            is_file = candidate.is_file()
        except (ValueError, OSError):
            return None
        if is_file and candidate != index:
            cache = IMMUTABLE if path.startswith(f"{HASHED_DIR}/") else SHORT
            return FileResponse(candidate, headers={"Cache-Control": cache})
        if path.startswith(f"{HASHED_DIR}/") or "." in path.rsplit("/", 1)[-1]:
            return None  # a missing file, not a client route
        return FileResponse(index, headers={"Cache-Control": NO_CACHE})

    async def not_found(request: Request, exc: Exception) -> Response:
        # `route` is set once a route matched: its own 404s (a missing session) stay JSON.
        if request.method in ("GET", "HEAD") and request.scope.get("route") is None:
            response = lookup(request.url.path.removeprefix("/"))
            if response is not None:
                return response
        return await http_exception_handler(request, cast(HTTPException, exc))

    app.add_exception_handler(404, not_found)
    return True
