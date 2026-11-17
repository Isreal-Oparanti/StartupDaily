# Startup Daily — Automated Video Generator

Fully automated video editing and rendering pipeline for **Startup Daily** YouTube Shorts.

---

## What It Does
1. **Downloads Video:** Accepts any YouTube, TikTok, X (Twitter), or Instagram link via `yt-dlp` (or a local file).
2. **Crops Watermarks:** Optional `--crop-bottom <pixels>` crops out unwanted watermarks (e.g. `startuparchive.org`).
3. **Frames into Template:** Fits the video into the exact Startup Daily 9:16 HD template with top header and circuit board footer.
4. **Draws Title:** Dynamically places your episode title in clean, bold white uppercase text on the orange bar.
5. **Auto-Captions:** Optional `--captions` uses Whisper AI to generate clean, centered subtitles inside the video window (padded so it never touches the orange bar).
6. **YouTube Ready:** Outputs standard 1080x1920 60/30fps MP4 ready to post via Postiz MCP.

---

## How to Run It

### 1. From a Link (e.g. YouTube / TikTok)
```powershell
python scripts/startup_daily/maker.py --url "https://www.youtube.com/watch?v=..." --title "ELON MUSK ON TESLA FACTORY SLEEP"
```

### 2. From a Link with Watermark Cropping (e.g. crop bottom 60px)
```powershell
python scripts/startup_daily/maker.py --url "https://..." --title "WHY ELON SLEPT ON THE FACTORY FLOOR" --crop-bottom 60
```

### 3. With Auto-Generated Captions (Whisper AI)
```powershell
python scripts/startup_daily/maker.py --url "https://..." --title "THE TRUTH ABOUT EARLY STAGE STARTUPS" --crop-bottom 60 --captions
```

### 4. From a Local Video File
```powershell
python scripts/startup_daily/maker.py --file "path/to/clip.mp4" --title "MY EPISODE TITLE"
```

---

## Output Location
All finished Shorts are saved to:
`scripts/startup_daily/output/`
