"""The personal Studio tool must be invisible to everyone but its owners."""

from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.v1 import studio
from app.core.auth import CurrentUser, require_current_user


def _client(monkeypatch, *, email: str) -> TestClient:
    monkeypatch.setattr(
        studio,
        "get_settings",
        lambda: SimpleNamespace(studio_owner_emails=frozenset({"owner@example.com"})),
    )
    app = FastAPI()
    app.include_router(studio.router, prefix="/api/v1/studio")
    app.dependency_overrides[require_current_user] = lambda: CurrentUser(id="u1", email=email)
    return TestClient(app)


def test_non_owner_gets_404_everywhere(monkeypatch) -> None:
    client = _client(monkeypatch, email="someone@example.com")

    for method, path in [
        ("get", "/api/v1/studio/jobs/abc"),
        ("get", "/api/v1/studio/video/out.mp4"),
        ("post", "/api/v1/studio/generate"),
        ("post", "/api/v1/studio/schedule-postiz"),
    ]:
        response = getattr(client, method)(path, **({"json": {}} if method == "post" else {}))
        assert response.status_code == 404, path
        assert response.json()["detail"] == "Not found.", path


def test_owner_reaches_studio(monkeypatch) -> None:
    client = _client(monkeypatch, email="Owner@Example.com")

    response = client.get("/api/v1/studio/jobs/abc")

    assert response.status_code == 404
    assert response.json()["detail"] == "Job not found"  # past the guard, into the route


def test_studio_api_is_off_by_default() -> None:
    from app.core.config import Settings

    assert Settings(_env_file=None).crowscap_studio_enabled is False
    assert Settings(_env_file=None).studio_owner_emails == frozenset()
