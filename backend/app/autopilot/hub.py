"""Laptop <-> always-on hub, so approving never needs the laptop.

The maker (laptop) makes Shorts whenever it is on and sends each finished one, video included,
to the hub (a small always-on server). The owner reviews on the hub from the email, on any
device. Approvals and rejections finish there (the hub schedules on Postiz). Change requests and
"Run now" need the maker: the hub keeps them, and the maker picks them up on its next sync
(every few minutes while it is on), does the work and sends the new version back.

Both sides share STUDIO_ACCESS_KEY; the maker calls the hub's API at HUB_URL/api/v1.
"""
from __future__ import annotations

import re
import shutil
import threading
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import requests

from app.api.v1 import studio
from app.autopilot import store
from app.core.config import get_settings

SYNC_EVERY = timedelta(minutes=3)
DECIDED = ("approved", "scheduling", "scheduled", "rejected")   # the hub's word is final for these
SYNC_LOCK = threading.Lock()
# What the hub sends back to the maker: decisions and the owner's words, never file paths.
CHANGE_FIELDS = ("id", "status", "feedback", "meta", "pending_change", "scheduled_at", "scheduled_human",
                 "postiz_post_id", "postiz_preview_url", "error", "updated_at")


def role() -> str:
    return (get_settings().studio_role or "all").strip().lower()


def is_hub() -> bool:
    return role() == "hub"


def is_maker() -> bool:
    return role() == "maker" and bool(get_settings().hub_url)


# ---------- hub side ----------

VIDEO_NAME = re.compile(r"^startup_daily_[A-Za-z0-9_]+\.(mp4|jpg)$")   # a Short, or its logo check picture


def video_path(name: str) -> Path:
    """Where the hub keeps a Short's video (or its logo check picture); only our own file names are accepted."""
    if not VIDEO_NAME.match(name):
        raise ValueError("bad video name")
    return studio.OUTPUT_DIR / name


def receive_item(item: dict) -> dict:
    """Stores a Short the maker finished (new, remade or changed as asked). Its video came first."""
    have = store.get_item(item["id"])
    if have and have["status"] in DECIDED:
        return have                      # decided here while the maker worked: keep the decision
    for field in ("output_filename", "check_image"):
        old, new = (have or {}).get(field), item.get(field)
        if old and old != new and VIDEO_NAME.match(old) and (new or field == "check_image"):
            video_path(old).unlink(missing_ok=True)
    for key in ("pending_change", "change_taken", "hub_dirty"):
        item.pop(key, None)
    store.save_item(item)
    return item


def changes_since(since: Optional[str]) -> dict:
    items = [i for i in store.list_items(None, limit=1000) if not since or i["updated_at"] >= since]
    return {"items": [{k: i.get(k) for k in CHANGE_FIELDS} for i in items],
            "run_requested": store.kv_get("run_requested"), "paused": store.kv_get("paused", False),
            "now": store.now_iso()}


# ---------- maker side ----------

def _url(path: str) -> str:
    return f"{get_settings().hub_url.rstrip('/')}/api/v1/autopilot{path}"


def _headers() -> dict:
    return {"X-Studio-Key": get_settings().studio_access_key_value or ""}


def push_item(item: dict, log=print) -> bool:
    """Sends a finished Short to the hub. Failures are logged and retried by the next sync."""
    if not is_maker() or item.get("status") not in ("review", "failed"):
        return False
    files = [studio.OUTPUT_DIR / item[k] for k in ("output_filename", "check_image") if item.get(k)]
    item["hub_dirty"] = True             # cleared once the hub has it; the next sync retries until then
    store.save_item(item)
    try:
        for path in files:
            if path.exists():
                with open(path, "rb") as f:
                    requests.put(_url(f"/sync/video/{path.name}"), headers=_headers(), data=f,
                                 timeout=900).raise_for_status()
        r = requests.post(_url("/sync/items"), headers=_headers(), json=item, timeout=60)
        r.raise_for_status()
        item["hub_dirty"] = False
        store.save_item(item)
        return True
    except Exception as e:
        log(f"Couldn't send it to the online review page yet ({type(e).__name__}); it retries automatically.")
        return False


def push_run_state(state: dict) -> None:
    if not is_maker():
        return
    try:
        requests.post(_url("/sync/run"), headers=_headers(), json=state, timeout=30)
    except Exception:
        pass


def sync(start_revision, start_run) -> None:
    """Pulls decisions and requests from the hub, and re-sends anything the hub missed."""
    if not is_maker() or not SYNC_LOCK.acquire(blocking=False):
        return
    try:
        since = store.kv_get("hub_since")
        r = requests.get(_url("/sync/changes"), headers=_headers(), params={"since": since or ""}, timeout=60)
        r.raise_for_status()
        data = r.json()
        for remote in data["items"]:
            local = store.get_item(remote["id"])
            if not local:
                continue
            apply_remote(local, remote, start_revision)
        store.kv_set("paused", bool(data.get("paused")))   # Pause/Resume pressed on the online page
        asked = data.get("run_requested")
        if asked and asked != store.kv_get("run_request_done"):
            store.kv_set("run_request_done", asked)
            start_run()
        store.kv_set("hub_since", data["now"])
        # Anything finished here that the hub doesn't have yet (it was down, or the laptop was offline).
        for item in store.list_items(["review", "failed"], limit=100):
            if item.get("hub_dirty"):
                push_item(item)
    except (requests.ConnectionError, requests.Timeout) as e:
        print(f"[hub] offline, will sync later: {type(e).__name__}")   # no traceback every 3 minutes
    except Exception:
        traceback.print_exc()
    finally:
        SYNC_LOCK.release()


def apply_remote(local: dict, remote: dict, start_revision) -> None:
    status = remote["status"]
    if status in DECIDED and local["status"] != status:
        for key in ("status", "feedback", "meta", "scheduled_at", "scheduled_human", "postiz_post_id",
                    "postiz_preview_url", "error"):
            local[key] = remote.get(key)
        if status == "rejected":
            reason = next((f["text"] for f in reversed(local["feedback"]) if f["kind"] == "reject"), "")
            store.mark_source(local["source_id"], "skipped", f"rejected: {reason}")
        if status == "scheduled":
            store.mark_source(local["source_id"], "used", "posted")
        if status in ("rejected", "scheduled"):
            from app.autopilot.pipeline import WORK_DIR   # late import: pipeline imports this module
            shutil.rmtree(WORK_DIR / local["id"], ignore_errors=True)
        local["hub_dirty"] = False                     # mirrors the hub; nothing to send back
        store.save_item(local)
        return
    change = remote.get("pending_change")
    if status == "revising" and change and local.get("change_taken") != change.get("at"):
        local.update(status="revising", change_taken=change.get("at"))
        store.save_item(local)
        start_revision(local["id"], change["text"])


def due(last: list) -> bool:
    now = datetime.now(timezone.utc)
    if now - last[0] >= SYNC_EVERY:
        last[0] = now
        return True
    return False
