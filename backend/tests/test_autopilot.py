"""Autopilot logic that must not silently break: matching, slots, picking, feedback."""

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.autopilot import original, pipeline, research, store
from app.core import auth
from app.main import app


@pytest.fixture()
def temp_store(tmp_path):
    store.use_database(tmp_path / "autopilot.db")
    yield store


def _words(text: str, start: float = 0.0, step: float = 0.4):
    return [(w, start + i * step) for i, w in enumerate(original._norm(text))]


SHORT = ("back in 2005 pretty close to when I first started at Facebook maybe this is week two "
         "trying to figure out what to do and Mark said if I can build Facebook you can build anything")
FILLER = "and so we talked about the market the product the team the culture the hiring plan " * 40


def test_align_finds_the_moment_despite_small_wording_differences() -> None:
    long_text = FILLER + SHORT.replace("maybe this", "maybe like um this") + " " + FILLER
    long = _words(long_text)
    m = original.align(_words(SHORT), long)
    assert m and m["ratio"] > 0.75
    start_index = len(original._norm(FILLER))
    assert abs(m["start"] - long[start_index][1]) < 1.0


def test_cut_starts_after_the_previous_word_and_stops_before_the_next() -> None:
    # Bezos at Stanford: "um" at 179.96, "WD-40" captioned at 180.84 (speech starts a little earlier)
    m = {"start": 180.84, "end": 262.44, "last": 261.6, "prev": 179.96, "next": 262.44}
    start, end = original.cut_bounds(m)
    assert 180.2 <= start < 180.84
    assert 261.6 + 0.4 <= end < 262.44


def test_align_rejects_a_different_talk() -> None:
    m = original.align(_words(SHORT), _words(FILLER * 3))
    assert m is None or m["ratio"] < original.MIN_MATCH


def test_description_links_skip_the_short_itself() -> None:
    desc = "Full video: https://www.youtube.com/watch?v=02fBBoZa9l4 | also https://youtu.be/abcdefghijk and https://youtu.be/SHORTID1234"
    assert original.description_links(desc, "SHORTID1234") == ["02fBBoZa9l4", "abcdefghijk"]


def test_next_free_slot_uses_wat_times_and_skips_taken_ones(monkeypatch) -> None:
    monkeypatch.setattr(pipeline, "get_settings", lambda: SimpleNamespace(post_slots="12:00,18:00", utc_offset_hours=1))
    morning = datetime(2026, 12, 22, 9, 0, tzinfo=timezone.utc)          # 10:00 WAT
    assert pipeline.iso_z(pipeline.next_free_slot(morning, set())) == "2026-12-22T11:00:00.000Z"
    taken = {"2026-12-22T11:00:00.000Z"}
    assert pipeline.iso_z(pipeline.next_free_slot(morning, taken)) == "2026-12-22T17:00:00.000Z"
    late = datetime(2026, 12, 22, 16, 50, tzinfo=timezone.utc)           # 17:50 WAT, 18:00 is too close
    assert pipeline.iso_z(pipeline.next_free_slot(late, set())) == "2026-12-23T11:00:00.000Z"


def _source(vid: str, title: str, views: int, channel: str = "C1") -> dict:
    return {"video_id": vid, "channel_id": channel, "channel": "Bell", "title": title, "description": "",
            "views": views, "published": "2026-01-01", "duration": 60}


def test_pick_without_ai_takes_top_outliers_one_per_speaker(temp_store) -> None:
    rows = [_source(f"v{i}", f"Filler clip {i}", 1000) for i in range(20)]
    rows += [_source("a", "Jeff Bezos on customers", 900_000), _source("b", "Jeff Bezos on regret", 800_000),
             _source("c", "Steve Jobs on focus", 500_000)]
    store.upsert_sources(rows)
    store.set_channel_stats("C1", "@bell", "Bell", full_scan=True)
    picks = research.pick_candidates(2)
    assert [p["video_id"] for p in picks] == ["a", "c"]


def test_reject_is_remembered_for_later_picks(temp_store, monkeypatch) -> None:
    monkeypatch.setattr(auth, "get_settings", lambda: SimpleNamespace(studio_access_key_value="k"))
    store.upsert_sources([_source("a", "Jeff Bezos on customers", 900_000)])
    item = store.new_item(status="review", source_id="a", source_title="Jeff Bezos on customers",
                          hook_title="JEFF BEZOS: CUSTOMERS FIRST")
    client = TestClient(app)
    res = client.post(f"/api/v1/autopilot/items/{item['id']}/reject", json={"reason": "too old, 1999 footage"},
                      headers={"X-Studio-Key": "k"})
    assert res.status_code == 200 and res.json()["status"] == "rejected"
    assert store.get_source("a")["status"] == "skipped"
    assert any("too old" in lesson for lesson in research.feedback_lessons())
    # Only Shorts waiting for review can be approved.
    again = client.post(f"/api/v1/autopilot/items/{item['id']}/approve", json={}, headers={"X-Studio-Key": "k"})
    assert again.status_code == 409


def test_approval_survives_postiz_being_down(temp_store, monkeypatch) -> None:
    item = store.new_item(status="review", source_id="a", hook_title="X", output_filename="x.mp4",
                          meta={"title": "Jeff Bezos on WD-40", "synopsis": "s", "hashtags": ["#a"], "tags": ["t"]})
    monkeypatch.setattr(pipeline, "postiz_up", lambda: (False, "Postiz is down (502)"))
    pipeline.approve_item(item["id"], {"title": "Edited title"})
    saved = store.get_item(item["id"])
    assert saved["status"] == "approved" and "502" in saved["error"]
    assert saved["meta"]["title"] == "Edited title #shorts"

    calls = []
    monkeypatch.setattr(pipeline, "postiz_up", lambda: (True, ""))
    monkeypatch.setattr(pipeline.studio, "schedule_postiz_short",
                        lambda **kw: calls.append(kw) or {"post_id": "p1", "preview_url": "u", "scheduled_date": kw["scheduled_date_utc"]})
    pipeline.retry_approved()
    saved = store.get_item(item["id"])
    assert saved["status"] == "scheduled" and saved["scheduled_at"] and not saved["error"]
    assert calls[0]["title"] == "Edited title #shorts"


def test_a_short_is_uploaded_to_postiz_once_even_if_retries_overlap(temp_store, monkeypatch) -> None:
    import threading
    item = store.new_item(status="approved", source_id="a", hook_title="X", output_filename="x.mp4",
                          meta={"title": "T #shorts", "synopsis": "s", "hashtags": [], "tags": []})
    monkeypatch.setattr(pipeline, "postiz_up", lambda: (True, ""))
    calls = []

    def slow_schedule(**kw):
        calls.append(kw)
        import time
        time.sleep(0.3)
        return {"post_id": f"p{len(calls)}", "preview_url": "u", "scheduled_date": kw["scheduled_date_utc"]}

    monkeypatch.setattr(pipeline.studio, "schedule_postiz_short", slow_schedule)
    threads = [threading.Thread(target=pipeline.retry_approved) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(calls) == 1 and store.get_item(item["id"])["status"] == "scheduled"


def test_a_run_cut_off_by_the_internet_retries_quietly_then_emails_once(temp_store, monkeypatch) -> None:
    import requests
    mails = []
    monkeypatch.setattr(pipeline.mailer, "send", lambda subject, body, log=None: mails.append(subject) or True)
    monkeypatch.setattr(pipeline.hub, "push_run_state", lambda state: None)
    monkeypatch.setattr(pipeline, "wait_for_internet", lambda log: None)
    monkeypatch.setattr(pipeline, "maybe_update_ytdlp", lambda log: None)

    def offline(log):
        raise requests.ConnectionError("Connection aborted (10054)")

    monkeypatch.setattr(pipeline.research, "refresh_sources", offline)
    pipeline.run_daily()
    retry = pipeline.pending_retry()
    assert retry and retry["tries"] == 1 and not mails

    pipeline.run_daily("retry")
    assert pipeline.pending_retry()["tries"] == 2 and not mails
    pipeline.run_daily("retry")
    assert pipeline.pending_retry() is None
    assert mails == ["Startup Daily autopilot: today's run failed"]
