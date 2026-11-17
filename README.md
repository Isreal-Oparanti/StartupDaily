# Startup Daily Studio

A personal tool for producing Startup Daily YouTube Shorts: download a clip, fit it into the 9:16 template, add the title and captions, and schedule it through Postiz.

It was moved out of the Crowscap repository so Crowscap can be licensed without it. The layout mirrors where each piece lived in Crowscap, so it can be dropped back into that app or one like it.

## What's here

- `scripts/startup_daily/` is the render engine (`maker.py`) and its template assets. It runs on its own from the command line; see its README. Needs ffmpeg, and Whisper for captions.
- `backend/app/api/v1/studio.py` is the FastAPI router that wraps the engine as jobs (`/studio/generate`, `/studio/jobs/{id}`, `/studio/video/{name}`, `/studio/schedule-postiz`). Every route is restricted to owner emails.
- `backend/tests/test_studio_access.py` checks that only owners can reach those routes.
- `frontend/app/studio/page.tsx` and `frontend/components/studio/studio-workspace.tsx` are the Next.js page and UI.
- `settings-snippet.txt` holds the settings fields and properties the router reads from the app's `Settings` class.

## Plugging it back into a FastAPI app

1. Add the fields from `settings-snippet.txt` to the app's pydantic `Settings`.
2. Mount the router only when enabled:

   ```python
   if get_settings().crowscap_studio_enabled:
       from app.api.v1 import studio
       api_router.include_router(studio.router, prefix="/studio")
   ```

3. Set `CROWSCAP_STUDIO_ENABLED=true`, `CROWSCAP_STUDIO_OWNER_EMAILS`, `POSTIZ_API_KEY`, `POSTIZ_YOUTUBE_INTEGRATION_ID` and `GEMINI_API_KEY` in the environment, never in code.
4. Keep `scripts/startup_daily/output/` out of git; renders are large.
