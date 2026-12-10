"""The built frontend is served from the API origin (T18a)."""

from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from ahoy.app import create_app
from ahoy.config import Settings
from ahoy.static import default_dist_dir, with_default_dist

INDEX = "<!doctype html><title>aHoy test</title>"
ORIGIN = "https://ahoy.test"


@pytest.fixture
def dist(tmp_path: Path) -> Path:
    d = tmp_path / "dist"
    (d / "assets").mkdir(parents=True)
    (d / "index.html").write_text(INDEX)
    (d / "assets" / "x.js").write_text("console.log(1)")
    (d / "favicon.svg").write_text("<svg/>")
    (tmp_path / "secret.txt").write_text("outside dist")
    return d


def client(dist: Path, tmp_path: Path) -> TestClient:
    settings = Settings(
        _env_file=None,
        ahoy_env="test",
        app_origin=ORIGIN,
        frontend_dist_dir=str(dist),
        repo_cache_dir=str(tmp_path / "cache"),
    )
    return TestClient(create_app(settings, "mock", "mock"), base_url=ORIGIN)


def test_root_and_deep_route_return_index(dist: Path, tmp_path: Path) -> None:
    c = client(dist, tmp_path)
    for path in ("/", "/some/deep/route"):
        r = c.get(path)
        assert r.status_code == 200
        assert r.text == INDEX
        assert r.headers["cache-control"] == "no-cache"


def test_asset_is_immutable(dist: Path, tmp_path: Path) -> None:
    r = client(dist, tmp_path).get("/assets/x.js")
    assert r.status_code == 200
    assert r.text == "console.log(1)"
    assert r.headers["cache-control"] == "public, max-age=31536000, immutable"


def test_missing_asset_is_404_not_index(dist: Path, tmp_path: Path) -> None:
    c = client(dist, tmp_path)
    assert c.get("/assets/nope.js").status_code == 404
    assert c.get("/nope.png").status_code == 404


def test_unknown_api_paths_are_json_404(dist: Path, tmp_path: Path) -> None:
    c = client(dist, tmp_path)
    for path in ("/api/nope", "/auth/nope", "/webhooks/nope"):
        r = c.get(path)
        assert r.status_code == 404
        assert r.headers["content-type"] == "application/json"
        assert r.json() == {"detail": "Not Found"}


def test_real_api_route_still_wins(dist: Path, tmp_path: Path) -> None:
    r = client(dist, tmp_path).get("/api/health")
    assert r.status_code == 200
    assert r.json()["provider"] == "mock"


def test_post_is_not_answered_by_index(dist: Path, tmp_path: Path) -> None:
    c = client(dist, tmp_path)
    headers = {"Origin": ORIGIN, "X-Ahoy-CSRF": "1"}
    r = c.post("/some/route", headers=headers)
    assert r.status_code == 404
    assert r.json() == {"detail": "Not Found"}
    assert INDEX not in c.post("/some/route").text  # no CSRF headers: 403 before routing


def test_head_is_served(dist: Path, tmp_path: Path) -> None:
    r = client(dist, tmp_path).head("/some/route")
    assert r.status_code == 200
    assert r.content == b""


@pytest.mark.parametrize(
    "path",
    ["/../secret.txt", "/%2e%2e/secret.txt", "/assets/../../secret.txt", "/..%2fsecret.txt"],
)
def test_traversal_is_refused(dist: Path, tmp_path: Path, path: str) -> None:
    r = client(dist, tmp_path).get(path)
    assert "outside dist" not in r.text
    assert INDEX not in r.text
    assert r.status_code in (400, 404)


def test_symlink_out_of_dist_is_refused(dist: Path, tmp_path: Path) -> None:
    (dist / "link.txt").symlink_to(tmp_path / "secret.txt")
    r = client(dist, tmp_path).get("/link.txt")
    assert "outside dist" not in r.text
    assert r.status_code == 404


def test_security_headers_on_index(dist: Path, tmp_path: Path) -> None:
    r = client(dist, tmp_path).get("/")
    assert "default-src 'self'" in r.headers["content-security-policy"]
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["referrer-policy"] == "same-origin"


def test_create_app_alone_serves_no_ui(tmp_path: Path) -> None:
    settings = Settings(_env_file=None, ahoy_env="test", app_origin=ORIGIN)
    settings.repo_cache_dir = str(tmp_path / "cache")
    app = TestClient(create_app(settings, "mock", "mock"), base_url=ORIGIN)
    assert app.get("/").status_code == 404


def test_serve_default_is_repo_frontend_dist() -> None:
    settings = with_default_dist(Settings(_env_file=None, ahoy_env="test", app_origin=ORIGIN))
    assert settings.frontend_dist_dir == str(default_dist_dir())
    assert default_dist_dir().parts[-2:] == ("frontend", "dist")


def test_missing_dist_is_api_only(tmp_path: Path) -> None:
    c = client(tmp_path / "absent", tmp_path)
    assert c.get("/").status_code == 404
    assert c.get("/api/health").status_code == 200


@pytest.mark.parametrize("path", ["/%00", "/assets/x.js%00", "/a%00b/c"])
def test_nul_in_path_is_404(dist: Path, tmp_path: Path, path: str) -> None:
    r = client(dist, tmp_path).get(path)
    assert r.status_code == 404
    assert r.json() == {"detail": "Not Found"}


def test_index_html_path_serves_index(dist: Path, tmp_path: Path) -> None:
    r = client(dist, tmp_path).get("/index.html")
    assert r.status_code == 200
    assert r.text == INDEX
    assert r.headers["cache-control"] == "no-cache"


def test_route_raised_404_keeps_json(dist: Path, tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,
        ahoy_env="test",
        app_origin=ORIGIN,
        frontend_dist_dir=str(dist),
        repo_cache_dir=str(tmp_path / "cache"),
    )
    app = create_app(settings, "mock", "mock")

    @app.get("/thing/{name}")
    def thing(name: str) -> None:
        raise HTTPException(status_code=404, detail="no such thing")

    r = TestClient(app, base_url=ORIGIN).get("/thing/x")
    assert r.status_code == 404
    assert r.json() == {"detail": "no such thing"}
