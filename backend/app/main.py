"""Startup Daily Studio API. Run from backend/: python -m uvicorn app.main:app --host 127.0.0.1 --port 8000"""

import os
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.v1 import studio
from app.autopilot import pipeline, routes as autopilot


@asynccontextmanager
async def lifespan(_: FastAPI):
    # The daily autopilot clock. STUDIO_AUTOPILOT_LOOP=0 keeps it off (tests, one-off scripts).
    if os.getenv("STUDIO_AUTOPILOT_LOOP", "1") != "0":
        pipeline.start_loop()
    yield


app = FastAPI(title="Startup Daily Studio", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
app.include_router(studio.router, prefix="/api/v1/studio")
app.include_router(autopilot.router, prefix="/api/v1/autopilot")


@app.get("/health")
def health() -> dict:
    return {"ok": True}
