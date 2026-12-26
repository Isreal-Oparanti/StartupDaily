"""Laptop <-> hub: decisions made online reach the laptop, change requests wait for it, and
nothing is decided twice."""

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.autopilot import hub, pipeline, store
from app.core import auth, login
from app.main import app

KEY = {"X-Studio-Key": "k"}


def _settings(role: str, **extra):
    return SimpleNamespace(studio_access_key_value="k", studio_role=role, hub_url=extra.get("hub_url"),
                           public_url=extra.get("public_url", "http://127.0.0.1:3000"))


@pytest.fixture()
def temp_store(tmp_path, monkeypatch):
    store.use_database(tmp_path / "autopilot.db")
    monkeypatch.setattr(hub.studio, "OUTPUT_DIR", tmp_path)
    yield tmp_path


def _as(monkeypatch, role: str, **extra) -> None:
    s = _settings(role, **extra)
    monkeypatch.setattr(hub, "get_settings", lambda: s)
    monkeypatch.setattr(auth, "get_settings", lambda: s)


def test_hub_keeps_change_requests_and_run_now_for_the_laptop(temp_store, monkeypatch) -> None:
    _as(monkeypatch, "hub")
    item = store.new_item(status="review", source_id="a", hook_title="X")
    client = TestClient(app)
    res = client.post(f"/api/v1/autopilot/items/{item['id']}/revise", json={"request": "cut the first 2 seconds"}, headers=KEY)
    assert res.json().get("queued")
    saved = store.get_item(item["id"])
    assert saved["status"] == "revising" and saved["pending_change"]["text"] == "cut the first 2 seconds"
    assert client.post("/api/v1/autopilot/run", json={}, headers=KEY).json().get("queued")
    changes = client.get("/api/v1/autopilot/sync/changes", headers=KEY).json()
    assert changes["run_requested"] and changes["items"][0]["pending_change"]


def test_hub_stores_the_video_and_item_but_never_undoes_a_decision(temp_store, monkeypatch) -> None:
    _as(monkeypatch, "hub")
    client = TestClient(app)
    assert client.put("/api/v1/autopilot/sync/video/startup_daily_abc.mp4", content=b"MP4", headers=KEY).status_code == 200
    assert (temp_store / "startup_daily_abc.mp4").read_bytes() == b"MP4"
    assert client.put("/api/v1/autopilot/sync/video/..%2F.env", content=b"x", headers=KEY).status_code in (400, 404)
    item = {"id": "abc", "status": "review", "created_at": "2026-12-25T00:00:00Z", "output_filename": "startup_daily_abc.mp4",
            "feedback": [], "source_id": "a"}
    assert client.post("/api/v1/autopilot/sync/items", json=item, headers=KEY).json()["status"] == "review"
    stored = store.get_item("abc")
    stored["status"] = "rejected"
    store.save_item(stored)
    assert client.post("/api/v1/autopilot/sync/items", json=item, headers=KEY).json()["status"] == "rejected"


def test_sync_routes_are_hidden_on_the_laptop(temp_store, monkeypatch) -> None:
    _as(monkeypatch, "all")
    assert TestClient(app).get("/api/v1/autopilot/sync/changes", headers=KEY).status_code == 404


def test_laptop_takes_decisions_and_change_requests_from_the_hub(temp_store, monkeypatch) -> None:
    _as(monkeypatch, "maker", hub_url="https://hub.example")
    store.upsert_sources([{"video_id": "a", "channel_id": "C", "channel": "B", "title": "t", "description": "",
                           "views": 1, "published": "2026-01-01", "duration": 60}])
    rejected = store.new_item(status="review", source_id="a", feedback=[])
    asked = store.new_item(status="review", source_id="a", feedback=[])
    remote_rejected = {**rejected, "status": "rejected", "feedback": [{"kind": "reject", "text": "old footage", "at": "t"}]}
    remote_asked = {**asked, "status": "revising", "pending_change": {"text": "shorter", "at": "2026-12-25T10:00:00Z"}}
    started = []
    for local, remote in ((rejected, remote_rejected), (asked, remote_asked)):
        hub.apply_remote(store.get_item(local["id"]), remote, lambda i, t: started.append((i, t)))
    assert store.get_item(rejected["id"])["status"] == "rejected"
    assert store.get_source("a")["status"] == "skipped"
    assert started == [(asked["id"], "shorter")]
    # The same request seen again on the next sync is not started twice.
    hub.apply_remote(store.get_item(asked["id"]), remote_asked, lambda i, t: started.append((i, t)))
    assert len(started) == 1


def test_laptop_refuses_decisions_so_they_happen_once_online(temp_store, monkeypatch) -> None:
    _as(monkeypatch, "maker", hub_url="https://hub.example")
    monkeypatch.setattr("app.autopilot.routes.get_settings", lambda: _settings("maker", hub_url="https://hub.example"))
    item = store.new_item(status="review", source_id="a")
    res = TestClient(app).post(f"/api/v1/autopilot/items/{item['id']}/approve", json={}, headers=KEY)
    assert res.status_code == 409 and "hub.example/review" in res.json()["detail"]


def test_online_email_links_sign_the_owner_in(monkeypatch) -> None:
    from app.autopilot import mailer
    s = _settings("maker", public_url="https://studio.example")
    monkeypatch.setattr(mailer, "get_settings", lambda: s)
    monkeypatch.setattr(login, "get_settings", lambda: s)
    link = mailer.review_link("abc")
    assert link.startswith("https://studio.example/api/login?t=") and link.endswith("next=/review/abc")
    local = _settings("all")
    monkeypatch.setattr(mailer, "get_settings", lambda: local)
    assert mailer.review_link("abc") == "http://127.0.0.1:3000/review/abc"


def test_hub_page_signs_in_from_the_email_link_only(temp_store, monkeypatch) -> None:
    from fastapi import FastAPI
    from app import hub_web
    s = _settings("hub", public_url="https://studio.example")
    for mod in (hub, auth, login, hub_web):
        monkeypatch.setattr(mod, "get_settings", lambda: s)
    web = FastAPI()
    web.include_router(hub_web.router)
    client = TestClient(web, base_url="https://studio.example")
    assert client.get("/web/api/items").status_code == 401
    assert client.get("/review").status_code == 401
    assert client.get("/api/login?t=123.bad", follow_redirects=False).status_code == 401
    res = client.get(f"/api/login?t={login.login_token()}&next=/review/abc", follow_redirects=False)
    assert res.status_code == 303 and res.headers["location"] == "/review/abc"
    assert client.get("/web/api/items").status_code == 200
    assert "Startup Daily" in client.get("/review/abc").text
    # Only our own video names, and only for a signed-in owner.
    assert client.get("/web/video/..%2F..%2F.env").status_code == 404


def test_hub_keeps_the_logo_check_picture_and_drops_the_old_one(temp_store, monkeypatch) -> None:
    from fastapi import FastAPI
    from app import hub_web
    _as(monkeypatch, "hub", public_url="https://studio.example")
    for mod in (login, hub_web):
        monkeypatch.setattr(mod, "get_settings", hub.get_settings)
    client = TestClient(app)
    for name in ("startup_daily_abc.mp4", "startup_daily_abc_check.jpg", "startup_daily_abc_v1.mp4", "startup_daily_abc_v1_check.jpg"):
        assert client.put(f"/api/v1/autopilot/sync/video/{name}", content=name.encode(), headers=KEY).status_code == 200
    item = {"id": "abc", "status": "review", "created_at": "2026-12-25T00:00:00Z", "feedback": [], "source_id": "a",
            "output_filename": "startup_daily_abc.mp4", "check_image": "startup_daily_abc_check.jpg"}
    client.post("/api/v1/autopilot/sync/items", json=item, headers=KEY)
    # A remake replaces both files: the old video and the old picture are deleted.
    client.post("/api/v1/autopilot/sync/items", headers=KEY,
                json=dict(item, output_filename="startup_daily_abc_v1.mp4", check_image="startup_daily_abc_v1_check.jpg"))
    assert not (temp_store / "startup_daily_abc.mp4").exists() and not (temp_store / "startup_daily_abc_check.jpg").exists()
    # A remake with no logo removed has no picture: the old one goes too.
    client.post("/api/v1/autopilot/sync/items", headers=KEY, json=dict(item, output_filename="startup_daily_abc_v1.mp4", check_image=None))
    assert not (temp_store / "startup_daily_abc_v1_check.jpg").exists() and (temp_store / "startup_daily_abc_v1.mp4").exists()

    web = FastAPI()
    web.include_router(hub_web.router)
    page = TestClient(web, base_url="https://studio.example")
    page.get(f"/api/login?t={login.login_token()}&next=/review", follow_redirects=False)
    client.post("/api/v1/autopilot/sync/items", headers=KEY, json=dict(item, check_image="startup_daily_abc_v2_check.jpg"))
    assert page.get("/web/api/items/abc").json()["check_image"] == "startup_daily_abc_v2_check.jpg"
    (temp_store / "startup_daily_abc_v2_check.jpg").write_bytes(b"JPG")
    res = page.get("/web/video/startup_daily_abc_v2_check.jpg")
    assert res.status_code == 200 and res.headers["content-type"] == "image/jpeg"
