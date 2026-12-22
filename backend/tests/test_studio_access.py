"""The studio API must answer only the Next.js proxy, which holds STUDIO_ACCESS_KEY."""

from types import SimpleNamespace

from fastapi.testclient import TestClient

from app.core import auth
from app.main import app

ROUTES = [
    ("get", "/api/v1/studio/jobs/abc"),
    ("get", "/api/v1/studio/video/out.mp4"),
    ("get", "/api/v1/studio/status"),
    ("post", "/api/v1/studio/generate"),
    ("post", "/api/v1/studio/schedule-postiz"),
    ("get", "/api/v1/autopilot/overview"),
    ("get", "/api/v1/autopilot/items"),
    ("get", "/api/v1/autopilot/items/abc"),
    ("post", "/api/v1/autopilot/items/abc/approve"),
    ("post", "/api/v1/autopilot/items/abc/revise"),
    ("post", "/api/v1/autopilot/items/abc/reject"),
    ("post", "/api/v1/autopilot/run"),
    ("post", "/api/v1/autopilot/pause"),
]


def _client(monkeypatch, key: str | None) -> TestClient:
    monkeypatch.setattr(auth, "get_settings", lambda: SimpleNamespace(studio_access_key_value=key))
    return TestClient(app)


def _call(client: TestClient, method: str, path: str, headers: dict | None = None):
    return getattr(client, method)(path, headers=headers or {}, **({"json": {}} if method == "post" else {}))


def test_missing_or_wrong_key_gets_404_everywhere(monkeypatch) -> None:
    client = _client(monkeypatch, "right-key")
    for method, path in ROUTES:
        for headers in (None, {"X-Studio-Key": "wrong-key"}):
            response = _call(client, method, path, headers)
            assert response.status_code == 404, path
            assert response.json()["detail"] == "Not found.", path


def test_right_key_reaches_studio(monkeypatch) -> None:
    client = _client(monkeypatch, "right-key")
    response = client.get("/api/v1/studio/jobs/abc", headers={"X-Studio-Key": "right-key"})
    assert response.status_code == 404
    assert response.json()["detail"] == "Job not found"  # past the guard, into the route


def test_unset_key_refuses_everything(monkeypatch) -> None:
    client = _client(monkeypatch, None)
    response = client.get("/api/v1/studio/jobs/abc", headers={"X-Studio-Key": ""})
    assert response.status_code == 503
