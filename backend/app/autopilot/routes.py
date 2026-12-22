"""Review queue and autopilot controls, behind the same studio key as every other route."""

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.autopilot import pipeline, research, store
from app.core.auth import require_studio_key
from app.core.config import get_settings

router = APIRouter(dependencies=[Depends(require_studio_key)])

PUBLIC_FIELDS = ("id", "created_at", "updated_at", "status", "source_id", "source_url", "source_title", "source_channel",
                 "source_views", "source_outlier", "source_duration", "why", "mode", "original", "original_unavailable",
                 "clip_start", "clip_end", "clip_height", "speaker", "hook_title", "meta", "settings", "output_filename", "feedback",
                 "scheduled_at", "scheduled_human", "postiz_preview_url", "error", "log", "version")


def public(item: dict, full: bool = False) -> dict:
    out = {k: item.get(k) for k in PUBLIC_FIELDS}
    if not full:
        out.pop("log", None)
    if item.get("output_filename"):
        out["video_url"] = f"/api/backend/studio/video/{item['output_filename']}"
    return out


def _item_or_404(item_id: str) -> dict:
    item = store.get_item(item_id)
    if not item:
        raise HTTPException(status_code=404, detail="Item not found")
    return item


class ApproveRequest(BaseModel):
    title: Optional[str] = None
    synopsis: Optional[str] = None
    hashtags: Optional[list[str]] = None
    tags: Optional[list[str]] = None


class ReviseRequest(BaseModel):
    request: str = Field(..., min_length=3, max_length=2000)


class RejectRequest(BaseModel):
    reason: str = Field("", max_length=2000)


class RunRequest(BaseModel):
    count: Optional[int] = Field(None, ge=1, le=10)


class PauseRequest(BaseModel):
    paused: bool


@router.get("/overview")
def overview():
    settings = get_settings()
    return {
        "enabled": settings.autopilot_enabled,
        "paused": store.kv_get("paused", False),
        "run_at": settings.autopilot_run_at,
        "per_day": settings.autopilot_per_day,
        "post_slots": settings.post_slots,
        "next_run_at": pipeline.next_run_at(),
        "next_slot": pipeline.iso_z(pipeline.next_free_slot()),
        "run": pipeline.run_state(),
        "counts": store.count_items(),
        "sources": store.source_counts(),
        "pool": len(store.candidate_pool(research.MIN_OUTLIER, research.MIN_VIEWS, 100_000)),
        "channels": store.list_channels(),
        "watched": research.watched_channels(),
        "lessons": research.feedback_lessons(),
        "email_ready": bool(settings.resend_api_key_value and settings.approval_email),
        "youtube_ready": bool(settings.youtube_data_api_key_value),
    }


@router.get("/items")
def items(status: Optional[str] = None):
    statuses = [s for s in (status or "").split(",") if s] or None
    return [public(i) for i in store.list_items(statuses, limit=200)]


@router.get("/items/{item_id}")
def item(item_id: str):
    out = public(_item_or_404(item_id), full=True)
    out["next_slot"] = pipeline.iso_z(pipeline.next_free_slot())
    out["next_slot_human"] = pipeline.human_time(out["next_slot"])
    return out


@router.post("/items/{item_id}/approve")
def approve(item_id: str, req: ApproveRequest):
    item = _item_or_404(item_id)
    if item["status"] != "review":
        raise HTTPException(status_code=409, detail=f"This Short is {item['status']}, not waiting for review.")
    item["status"] = "scheduling"
    store.save_item(item)
    pipeline.in_background(pipeline.approve_item, item_id, req.model_dump(exclude_none=True))
    # approve_item records the approval, then schedules on Postiz, or keeps it "approved" and retries.
    return {"ok": True}


@router.post("/items/{item_id}/revise")
def revise(item_id: str, req: ReviseRequest):
    item = _item_or_404(item_id)
    if item["status"] != "review":
        raise HTTPException(status_code=409, detail=f"This Short is {item['status']}, not waiting for review.")
    item["status"] = "revising"
    store.save_item(item)
    pipeline.in_background(pipeline.revise_item, item_id, req.request)
    return {"ok": True}


@router.post("/items/{item_id}/reject")
def reject(item_id: str, req: RejectRequest):
    item = _item_or_404(item_id)
    if item["status"] not in ("review", "failed"):
        raise HTTPException(status_code=409, detail=f"This Short is {item['status']}.")
    return public(pipeline.reject_item(item_id, req.reason))


@router.post("/run")
def run_now(req: RunRequest):
    if pipeline.RUN_LOCK.locked():
        raise HTTPException(status_code=409, detail="A run is already going.")
    pipeline.in_background(pipeline.run_daily, "manual", req.count)
    return {"ok": True}


@router.post("/pause")
def pause(req: PauseRequest):
    store.kv_set("paused", req.paused)
    return {"paused": req.paused}
