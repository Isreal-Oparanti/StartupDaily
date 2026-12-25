"""Startup Daily Studio API. Run from backend/: python -m uvicorn app.main:app --host 127.0.0.1 --port 8000"""

import os
import sys
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.v1 import studio
from app.autopilot import hub, pipeline, routes as autopilot

# When the scheduled task starts the API hidden, Windows gives it a cp1252 log stream, and one
# emoji in a video title (common on Shorts) used to crash the whole daily run. Log in UTF-8 instead.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass


@asynccontextmanager
async def lifespan(_: FastAPI):
    # The daily autopilot clock. STUDIO_AUTOPILOT_LOOP=0 keeps it off (tests, one-off scripts).
    if os.getenv("STUDIO_AUTOPILOT_LOOP", "1") != "0":
        pipeline.start_loop()
    yield


app = FastAPI(title="Startup Daily Studio", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
app.include_router(studio.router, prefix="/api/v1/studio")
app.include_router(autopilot.router, prefix="/api/v1/autopilot")

# On the always-on hub the API also serves the phone-friendly review page and its sign-in.
if hub.is_hub():
    from app import hub_web
    app.include_router(hub_web.router)


@app.get("/health")
def health() -> dict:
    return {"ok": True}
