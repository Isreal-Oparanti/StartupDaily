"""The online review page, served by the hub itself (no Node on the small server).

Email links go to /api/login?t=<token>&next=/review/<id>; a valid token sets a session
cookie (same token format as app/core/login.py and the laptop's Next.js page). The page is
one small HTML file that talks to /web/api/*, which wraps the same review functions the
laptop's page uses, so approving here behaves exactly the same.
"""
import hashlib
import hmac
import time
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Cookie, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse

from app.api.v1 import studio
from app.autopilot import hub, routes
from app.core import login
from app.core.config import get_settings

router = APIRouter()
PAGE = Path(__file__).resolve().parent / "static" / "hub.html"
COOKIE = "sd_session"
SESSION_DAYS = 60


def _valid(purpose: str, token: Optional[str]) -> bool:
    key = get_settings().studio_access_key_value
    if not token or not key or "." not in token:
        return False
    exp_text, sig = token.split(".", 1)
    if not exp_text.isdigit() or int(exp_text) < time.time():
        return False
    want = hmac.new(key.encode(), f"{purpose}:{exp_text}".encode(), hashlib.sha256).hexdigest()[:32]
    return hmac.compare_digest(want, sig)


def _signed_in(session: Optional[str]) -> None:
    if not _valid("session", session):
        raise HTTPException(status_code=401, detail="Please sign in: open the link in your latest Startup Daily email.")


EXPIRED = ("<!doctype html><meta name=viewport content='width=device-width,initial-scale=1'>"
           "<body style='font-family:system-ui;background:#0b0b0d;color:#eee;padding:32px;max-width:480px;margin:auto'>"
           "<h2>{title}</h2><p style='color:#aaa'>Open the link in your latest Startup Daily email. "
           "Links work for 14 days.</p></body>")


@router.get("/api/login")
def sign_in(t: str = "", next: str = "/review"):
    if not _valid("login", t):
        return HTMLResponse(EXPIRED.format(title="This link has expired"), status_code=401)
    target = next if next.startswith("/review") else "/review"
    res = RedirectResponse(target, status_code=303)
    res.set_cookie(COOKIE, login.sign("session", SESSION_DAYS), max_age=SESSION_DAYS * 86400,
                   httponly=True, secure=get_settings().public_url.startswith("https://"), samesite="lax")
    return res


@router.get("/", include_in_schema=False)
def home():
    return RedirectResponse("/review")


@router.get("/review", include_in_schema=False)
@router.get("/review/{item_id}", include_in_schema=False)
def page(item_id: str = "", sd_session: Optional[str] = Cookie(default=None)):
    if not _valid("session", sd_session):
        return HTMLResponse(EXPIRED.format(title="Sign in from your email"), status_code=401)
    return HTMLResponse(PAGE.read_text(encoding="utf-8"), headers={"Cache-Control": "no-store"})


# ---------- what the page calls (cookie sign-in instead of the studio key) ----------

@router.get("/web/api/overview")
def web_overview(sd_session: Optional[str] = Cookie(default=None)):
    _signed_in(sd_session)
    o = routes.overview()
    return {k: o.get(k) for k in ("run", "counts", "lessons", "next_slot", "paused", "run_requested", "post_slots")}


@router.get("/web/api/items")
def web_items(status: Optional[str] = None, sd_session: Optional[str] = Cookie(default=None)):
    _signed_in(sd_session)
    return routes.items(status)


@router.get("/web/api/items/{item_id}")
def web_item(item_id: str, sd_session: Optional[str] = Cookie(default=None)):
    _signed_in(sd_session)
    return routes.item(item_id)


def _same_site(request: Request) -> None:
    origin = request.headers.get("origin")
    if origin and origin.split("://", 1)[-1] != request.headers.get("host"):
        raise HTTPException(status_code=403, detail="Cross-site request refused.")


@router.post("/web/api/items/{item_id}/approve")
def web_approve(item_id: str, req: routes.ApproveRequest, request: Request, sd_session: Optional[str] = Cookie(default=None)):
    _signed_in(sd_session)
    _same_site(request)
    return routes.approve(item_id, req)


@router.post("/web/api/items/{item_id}/revise")
def web_revise(item_id: str, req: routes.ReviseRequest, request: Request, sd_session: Optional[str] = Cookie(default=None)):
    _signed_in(sd_session)
    _same_site(request)
    return routes.revise(item_id, req)


@router.post("/web/api/items/{item_id}/reject")
def web_reject(item_id: str, req: routes.RejectRequest, request: Request, sd_session: Optional[str] = Cookie(default=None)):
    _signed_in(sd_session)
    _same_site(request)
    return routes.reject(item_id, req)


@router.post("/web/api/run")
def web_run(request: Request, sd_session: Optional[str] = Cookie(default=None)):
    _signed_in(sd_session)
    _same_site(request)
    return routes.run_now(routes.RunRequest())


@router.post("/web/api/pause")
def web_pause(req: routes.PauseRequest, request: Request, sd_session: Optional[str] = Cookie(default=None)):
    _signed_in(sd_session)
    _same_site(request)
    return routes.pause(req)


@router.get("/web/video/{name}")
def web_video(name: str, sd_session: Optional[str] = Cookie(default=None)):
    _signed_in(sd_session)
    try:
        path = hub.video_path(name)
    except ValueError:
        raise HTTPException(status_code=404, detail="Not found.")
    if not path.exists():
        raise HTTPException(status_code=404, detail="Video not here yet.")
    if path.suffix == ".jpg":
        return FileResponse(str(path), media_type="image/jpeg")   # the logo before/after picture
    return FileResponse(str(path), media_type="video/mp4")   # supports Range, so the player can seek
