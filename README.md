# Startup Daily Studio

A personal tool that makes Startup Daily YouTube Shorts, mostly on its own:

1. **Research.** Every morning it studies the channels in `config/channels.json` (Startup Bell and Startup Archive to start). It looks for Shorts that beat that channel's usual views by a wide margin. The evidence is their views, not a guess.
2. **Full original.** For each pick it searches for the long video the Short was cut from. It uses the "Full video" link when the description has one, otherwise a YouTube search. It proves a match by comparing the spoken words, then downloads just that moment from the original in HD.
3. **Remake.** If no original is found, it remakes the Short itself: reposter titles cropped off, watermarks filled in, sharpened.
4. **Template.** Either way the video gets the Startup Daily template, the speaker's name on the banner, captions, the SD badge, and a YouTube title, description and tags.
5. **Review email.** You get one email with a button per Short. The button opens its review page, where you **approve** it (scheduled on Postiz in the next posting slot), **ask for a change** in plain words, or **reject** it with a reason. The picker reads your reasons and change requests before choosing the next batch.
6. **Results.** The email also shows how your latest Shorts are doing.

Nothing is posted until you press Approve.

It runs only on this computer (http://127.0.0.1:3000), so the email's buttons open on this laptop.

## First time

Needs Python 3, Node.js and ffmpeg on the PATH. Double-click **`setup.bat`**. It:
- installs the Python and web packages
- creates `.env` with a fresh access key
- registers the Windows scheduled task "Startup Daily Studio", which keeps the studio running in the background (at sign-in and hourly)

Keys in `.env` (see `.env.example`):
- `GEMINI_API_KEY`: picking, banner hooks, titles, watermark finding, change requests.
- `YOUTUBE_DATA_API_KEY`: view counts of the watched channels and of your own.
- `RESEND_API_KEY`, `APPROVAL_EMAIL`: the review emails.
- `POSTIZ_API_KEY`, `POSTIZ_YOUTUBE_INTEGRATION_ID`: scheduling to the Startup Daily channel.

Optional settings, with their defaults:
- `AUTOPILOT_RUN_AT=07:00` (WAT)
- `AUTOPILOT_PER_DAY=3`
- `POST_SLOTS=12:00,18:00` (WAT)
- `AUTOPILOT_ENABLED=true`

If the laptop is off at the run time, the run happens as soon as it's on again.

## Every day

Nothing. Open the email and decide.

- **`start.bat`**: opens the review queue in your browser, starting the studio first if it isn't running.
- **`stop.bat`**: stops it until the next sign-in or the next hourly check.
- On the review queue: **Run now** makes a batch immediately; **Pause** stops the daily run.
- **Make one by hand** (the old page) still turns any pasted link into a Short.
- To watch more channels, add their `@handle` to `config/channels.json`.

## What each video gets

- **Best source:** the matching minute cut from the full original in up to 1080p when it can be found, otherwise the Short itself.
- **Clean footage:** everything a reposter added around the clip (their header, title, banners, website) is cropped off, whether the backdrop is black or not.
- **Watermarks removed:** Gemini marks logos, handles and URLs on three frames. The exact shape is measured from the pixels that never change, and only that shape is filled in. Never cropped, so the footage keeps its shape.
- **Captions:** ours for footage from the original. For a remade Short, only if it doesn't already show captions.
- **Speaker name on the banner:** read from the title, tags, transcript or on-screen text. Never guessed from a face.
- **Startup Daily badge:** the SD mark in the top-right corner of the footage. Rebuild it from `assets/logo.png` with `python scripts/startup_daily/make_logo_assets.py`.
- **Sharper picture:** light denoise, Lanczos scaling and contrast-adaptive sharpening, encoded at CRF 17.

## What's here

- `scripts/startup_daily/maker.py`: the render engine. It also runs on its own: `python scripts/startup_daily/maker.py --url "<link>" --title "<TITLE>" --captions`.
- `backend/`: the FastAPI app (`app/main.py`):
  - `/api/v1/studio` is the by-hand jobs.
  - `/api/v1/autopilot` is the review queue, with the daily clock in `app/autopilot/pipeline.py`.
  - Every route requires the `STUDIO_ACCESS_KEY`. Tests: `cd backend && python -m pytest`.
- `backend/app/autopilot/`:
  - `research.py`: which Shorts are proven
  - `original.py`: finding and cutting the original
  - `pipeline.py`: making, changes, approval and the daily run
  - `mailer.py`: emails
  - `store.py`: the SQLite memory in `data/autopilot.db`
- `frontend/`: the Next.js pages: `/review` (the queue) and `/` (make one by hand). The `/api/backend/*` proxy adds the access key and refuses requests from other websites.
- Finished videos go to `scripts/startup_daily/output/`; logs go to `data/logs/` (neither is in git).

## Notes

- **Postiz upload:** to get a video into Postiz, the backend first uploads it to catbox.moe, a public file host, and gives Postiz that link. Anyone with the link can download the file.
- **YouTube blocks:** YouTube sometimes asks downloaders to "confirm you're not a bot". The studio retries other ways in and updates yt-dlp weekly. A Short it can't get is skipped and listed in the email.
