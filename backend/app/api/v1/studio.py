import os
import sys
import uuid
import time
import subprocess
import threading
import traceback
from pathlib import Path
from typing import Dict, Any, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from app.core.auth import require_studio_key
from app.core.config import get_settings

# Dynamically locate the scripts/startup_daily directory by walking up
current = Path(__file__).resolve()
SCRIPTS_DIR = None
for parent in [current] + list(current.parents):
    candidate = parent / "scripts" / "startup_daily"
    if candidate.exists() and (candidate / "maker.py").exists():
        SCRIPTS_DIR = candidate
        break

if not SCRIPTS_DIR:
    # Repo-relative default (backend/app/api/v1/studio.py -> <repo>/scripts/startup_daily).
    SCRIPTS_DIR = current.parents[4] / "scripts" / "startup_daily"

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from maker import YTDLP  # noqa: E402  (shared yt-dlp base command)

router = APIRouter(dependencies=[Depends(require_studio_key)])

OUTPUT_DIR = SCRIPTS_DIR / "output"
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

# In-memory job tracker
# job_id -> dict with status, progress, stage, logs, output_file, error
JOBS: Dict[str, Dict[str, Any]] = {}


def _postiz_config() -> tuple[str, str, str]:
    """(base URL, API key, YouTube integration id) from settings; never hard-coded."""
    settings = get_settings()
    api_key = settings.postiz_api_key_value
    integration_id = settings.postiz_youtube_integration_id
    if not api_key or not integration_id:
        raise HTTPException(
            status_code=503,
            detail="Postiz is not configured. Set POSTIZ_API_KEY and POSTIZ_YOUTUBE_INTEGRATION_ID.",
        )
    return settings.postiz_url.rstrip("/"), api_key, integration_id


class GenerateRequest(BaseModel):
    url: str = Field(..., description="Source video URL (YouTube, TikTok, Twitter/X)")
    title: str = Field(..., description="Title to display on the orange bar")
    crop_top: int = Field(0, description="Pixels to crop from top (removes top titles)")
    crop_bottom: int = Field(0, description="Pixels to crop from bottom (removes watermarks)")
    auto_crop: bool = Field(True, description="Auto-detect genuine video footage and remove third-party text/watermarks")
    captions: bool = Field(False, description="Whether to auto-transcribe and burn captions")
    remove_watermark: bool = Field(True, description="Find watermarks with Gemini and fill them in")
    auto_schedule: bool = Field(False, description="Whether to auto-generate SEO description/tags and queue to Postiz")


class GenerateResponse(BaseModel):
    job_id: str
    message: str


class SuggestTitleRequest(BaseModel):
    url: str = Field(..., description="Source video URL to extract and revamp title for")


class SuggestTitleResponse(BaseModel):
    raw_title: str
    revamped_title: str


class GenerateMetadataRequest(BaseModel):
    raw_title: str = Field("", description="Raw video title from source clip")
    hook_title: str = Field(..., description="Banner hook title")
    transcript: str = Field("", description="Verbatim spoken transcript if available")


class GenerateMetadataResponse(BaseModel):
    title: str
    synopsis: str
    description: str
    hashtags: list[str]
    tags: list[str]
    scheduled_date_utc: str
    scheduled_date_formatted: str


class SchedulePostizRequest(BaseModel):
    output_filename: str = Field(..., description="Rendered video filename")
    title: str = Field(..., description="YouTube video title")
    description: str = Field(..., description="YouTube video description")
    tags: list[str] = Field(default_factory=list, description="YouTube search tags")
    scheduled_date_utc: Optional[str] = Field(None, description="ISO timestamp for schedule, defaults to 6PM WAT")
    post_type: str = Field("schedule", description="Post type: schedule, draft, now")


class SchedulePostizResponse(BaseModel):
    success: bool
    post_id: str
    preview_url: str
    scheduled_date: str


def fetch_raw_video_title(url: str) -> str:
    """Extracts raw title from video URL using yt-dlp."""
    try:
        clean_url = url.split("?")[0].strip() if "?" in url else url.strip()
        cmd = YTDLP + ["--get-title", clean_url]
        res = subprocess.run(cmd, capture_output=True, encoding="utf-8", errors="replace", timeout=30)
        if res.returncode == 0 and res.stdout.strip():
            # Drop hashtags: "Life rewards action #shorts #viral" -> "Life rewards action"
            words = [w for w in res.stdout.strip().split() if not w.startswith("#")]
            return " ".join(words).strip(" .|-")
    except Exception as e:
        print(f"[!] Raw title extraction failed: {e}")
    return ""


def to_clean_title_case(text: str) -> str:
    """Ensures YouTube title is in natural Title Case and never screaming ALL CAPS."""
    if not text:
        return ""
    words = text.strip().split()
    lower_exceptions = {"a", "an", "the", "and", "but", "or", "for", "nor", "on", "at", "to", "by", "in", "of"}
    clean_words = []
    for i, w in enumerate(words):
        if w.startswith("#"):
            clean_words.append(w.lower())
            continue
        w_lower = w.lower()
        if i == 0 or w_lower not in lower_exceptions or (i > 0 and words[i-1].endswith(":")):
            clean_words.append(w.capitalize())
        else:
            clean_words.append(w_lower)
    return " ".join(clean_words)


def call_studio_llm(prompt: str, system_prompt: str = "", image_jpeg: Optional[bytes] = None) -> str:
    """
    Executes an LLM call for YouTube Studio Automation via Google Gemini's free tier.
    Raises when Gemini is not configured or every model fails; callers fall back to
    the raw title or a default template.
    """
    gemini_key = os.getenv("GEMINI_API_KEY") or get_settings().gemini_api_key_value
    if not gemini_key:
        raise RuntimeError("GEMINI_API_KEY is not set")

    if gemini_key:
        try:
            from openai import OpenAI
            gemini_client = OpenAI(
                api_key=gemini_key,
                base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
                timeout=30.0,
                max_retries=1,
            )
            messages = []
            if system_prompt:
                messages.append({"role": "system", "content": system_prompt})
            if image_jpeg:
                import base64
                data_url = "data:image/jpeg;base64," + base64.b64encode(image_jpeg).decode()
                messages.append({"role": "user", "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": data_url}},
                ]})
            else:
                messages.append({"role": "user", "content": prompt})

            models_to_try = ["gemini-3.5-flash-lite", "gemini-flash-lite-latest", "gemini-3.1-flash-lite"]
            for gem_model in models_to_try:
                try:
                    completion = gemini_client.chat.completions.create(
                        model=gem_model,
                        messages=messages,
                        temperature=0.2,
                    )
                    content = completion.choices[0].message.content
                    if content and content.strip():
                        return content.strip()
                except Exception as model_err:
                    print(f"[!] Gemini {gem_model} attempt: {model_err}, trying next...")
        except Exception as e:
            print(f"[!] Gemini studio engine failed ({e})")

    raise RuntimeError("Gemini returned no answer from any model")


def fetch_video_hints(url: str) -> str:
    """Description and tags from the source page: repost pages often name the speaker only there."""
    try:
        clean_url = url.split("?")[0].strip()
        cmd = YTDLP + ["--skip-download", "--print", "%(description)s", "--print", "%(tags)s", clean_url]
        res = subprocess.run(cmd, capture_output=True, encoding="utf-8", errors="replace", timeout=30)
        if res.returncode == 0:
            return res.stdout.strip()[:1000]
    except Exception as e:
        print(f"[!] Video description/tags fetch failed: {e}")
    return ""


def grab_frame_jpeg(video_path: Path, at: float = 0.25, rows: Optional[tuple[int, int]] = None) -> Optional[bytes]:
    """One frame (at this fraction of the clip, optionally only rows y0..y1) as JPEG bytes, for Gemini."""
    try:
        dur = float(subprocess.check_output(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(video_path)],
            text=True).strip())
        res = subprocess.run(
            ["ffmpeg", "-v", "error", "-ss", f"{dur * at:.2f}", "-i", str(video_path), "-vframes", "1",
             "-vf", (f"crop=iw:{rows[1] - rows[0]}:0:{rows[0]}," if rows else "") + "scale=720:-2", "-f", "image2", "-c:v", "mjpeg", "pipe:1"],
            capture_output=True, timeout=60)
        return res.stdout or None
    except Exception as e:
        print(f"[!] Frame grab failed: {e}")
        return None


WATERMARK_PROMPT = """List every WATERMARK in this video frame: channel names, logos, handles (@name), website URLs or "Source:" credits added on top of the footage by an editor.
Do NOT include subtitles/captions of speech, and do NOT include anything that is physically part of the filmed scene (signs, screens, clothing).
Return ONLY JSON: [{"label": "...", "box_2d": [ymin, xmin, ymax, xmax]}] with coordinates normalised to 0-1000. Return [] if there is none."""


def _ask_watermark_boxes(frame_jpeg: bytes) -> list[dict]:
    import json
    raw = call_studio_llm(WATERMARK_PROMPT, image_jpeg=frame_jpeg).strip()
    raw = raw.removeprefix("```json").removeprefix("```").removesuffix("```").strip()
    found = json.loads(raw)
    return [b for b in found if isinstance(b, dict) and len(b.get("box_2d", [])) == 4]


def _overlap(a: list, b: list) -> float:
    """Intersection over union of two [ymin, xmin, ymax, xmax] boxes."""
    iy = max(0, min(a[2], b[2]) - max(a[0], b[0]))
    ix = max(0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = iy * ix
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def find_watermarks(video_path: Path, rows: Optional[tuple[int, int]] = None) -> list[tuple[str, tuple[int, int, int, int]]]:
    """
    Gemini marks watermarks on three frames spread over the clip (only the footage rows, so a
    small logo is big enough to notice). A watermark stays put, so only marks found in the same
    place in at least two frames are kept; a passing sign or a one-off caption is dropped.
    Returns [(label, (x0, y0, x1, y1) in source pixels)].
    """
    out = subprocess.check_output(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
         "-of", "csv=p=0", str(video_path)], text=True)
    w, h = (int(v) for v in out.strip().splitlines()[0].split(",")[:2])
    y0, y1 = rows if rows else (0, h)

    # Each group: [union box, labels, frames it was seen in]
    groups: list[list] = []
    for frame_no, at in enumerate((0.25, 0.5, 0.75)):
        frame = grab_frame_jpeg(video_path, at, rows)
        if not frame:
            continue
        for mark in _ask_watermark_boxes(frame):
            box = mark["box_2d"]
            group = next((g for g in groups if _overlap(g[0], box) >= 0.3), None)
            if group:
                group[0] = [min(group[0][0], box[0]), min(group[0][1], box[1]), max(group[0][2], box[2]), max(group[0][3], box[3])]
                group[2].add(frame_no)
            else:
                groups.append([list(box), str(mark.get("label", "watermark")), {frame_no}])

    kept = []
    for (ymin, xmin, ymax, xmax), label, seen in groups:
        if len(seen) >= 2:
            kept.append((label, (int(xmin * w / 1000), y0 + int(ymin * (y1 - y0) / 1000),
                                 int(xmax * w / 1000), y0 + int(ymax * (y1 - y0) / 1000))))
    return kept


def extract_speaker_name(raw_title: str, transcript: str = "", hints: str = "", frame_jpeg: Optional[bytes] = None) -> str:
    """
    The speaker's name, but only if it is written somewhere: the title, description/tags,
    the transcript, or on-screen text in the frame. Never identified from a face.
    Returns clean Name (e.g. 'Naval Ravikant') or '' if none is written.
    """
    if not raw_title and not transcript and not hints and not frame_jpeg:
        return ""

    prompt = f"""Who is the person speaking in this video clip?

Use ONLY names that are written down in one of these:
- the video title, description or tags below (tags may be misspelled or joined, e.g. "conorneil")
- the spoken transcript (e.g. someone introducing themselves or being introduced)
- text visible in the attached frame, if any (on-screen captions like "Name: quote", "Source: Name", name tags)

Rules:
1. NEVER identify anyone from their face or appearance. If no name is written, answer NONE.
2. Ignore names of repost channels and pages (e.g. "Grow As Entrepreneurs"); only a person's name counts.
3. When the same name appears in several places, use the spelling shown on screen.
4. Return ONLY the person's full name, or NONE. No explanation, no quotation marks.

Video Title: "{raw_title}"
Description and tags: "{hints}"
Spoken Audio Snippet: "{transcript[:300] if transcript else ''}"
"""
    try:
        res = call_studio_llm(prompt, image_jpeg=frame_jpeg)
        cleaned = res.strip().replace('"', '').replace("'", "").replace("*", "").strip()
        if cleaned.upper() in ["NONE", "N/A", "UNKNOWN", "NO", "NONE."]:
            return ""
        words = cleaned.split()
        if 1 <= len(words) <= 4 and not any(w in cleaned.lower() for w in ["video", "short", "daily", "founder", "startup", "exclusive"]):
            return " ".join(w.capitalize() for w in words)
    except Exception as e:
        print(f"[!] Speaker extraction failed: {e}")
    return ""


def revamp_title(raw_title: str) -> str:
    """Uses free Gemini fast model to craft a punchy, high-retention Startup Daily hook for the orange banner."""
    if not raw_title or not raw_title.strip():
        return ""
    speaker = extract_speaker_name(raw_title)
    prefix = f"{speaker.upper()}: " if speaker else ""
    anchor_rule = f"""SPEAKER IDENTITY: {speaker}
MANDATORY: You MUST start the banner title with: "{speaker.upper()}: "
Do NOT substitute or use ANY other name under any circumstances.""" if speaker else """SPEAKER IDENTITY: None
Craft a punchy hook starting with "STARTUP DAILY: " or a strong action verb."""

    try:
        prompt = f"""You are the head writer for Startup Daily, a media brand for founders and entrepreneurs.
Rewrite the following raw video title into a punchy, high-CTR hook for a vertical Short orange banner.

{anchor_rule}

Rules:
1. Format: ALL CAPS.
2. Length: 4 to 8 words maximum (must fit cleanly across the bottom orange banner).
3. The hook must describe the SPECIFIC claim, action, or insight — NOT a vague noun.
4. BANNED VAGUE WORDS: SECRETS, MINDSET, SUCCESS, LESSONS, TRUTH, HUSTLE, GRIND.
5. Output ONLY the single banner title string in ALL CAPS. No quotes, explanations, or extra punctuation.

Raw Title: {raw_title}"""
        res = call_studio_llm(prompt)
        cleaned = res.strip().replace('"', '').replace("'", "").replace("*", "").upper()
        lines = [l.strip() for l in cleaned.splitlines() if l.strip()]
        if lines:
            out = lines[0]
            if speaker and not out.startswith(speaker.upper()):
                out = f"{speaker.upper()}: {out}"
            return out
        return raw_title.strip().upper()
    except Exception as e:
        print(f"[!] Title revamping failed ({e}), using raw title.")
        return raw_title.strip().upper()


def generate_hook_from_transcript(transcript: str, raw_title: str = "", speaker: Optional[str] = None,
                                  proven_title: Optional[str] = None, proven_views: int = 0) -> str:
    """
    Uses Gemini fast model to extract a punchy, high-retention orange banner hook
    anchored with the founder/speaker's verified name directly from the spoken transcript and raw title.
    """
    if not transcript or not transcript.strip():
        return revamp_title(raw_title) if raw_title else "STARTUP DAILY EXCLUSIVE"

    if speaker is None:
        speaker = extract_speaker_name(raw_title, transcript)
    prefix = f"{speaker.upper()}: " if speaker else ""
    anchor_rule = f"""SPEAKER IDENTITY (LOCKED): {speaker}
MANDATORY: You MUST start the banner title with: "{speaker.upper()}: "
Do NOT substitute, invent, or use ANY other name under any circumstances.""" if speaker else """SPEAKER IDENTITY: Unknown / None
Craft a punchy hook starting with "STARTUP DAILY: " or a strong action verb."""
    proven = (f"\nThe Short we are remaking was titled \"{proven_title}\" and got {proven_views:,} views. "
              "Keep the angle that made it work (who and what it is about), in our own words.\n") if proven_title else ""

    try:
        prompt = f"""You are the executive producer for Startup Daily packaging viral shorts for founders.
Write ONE hook title for the ON-VIDEO ORANGE BANNER based on what was spoken in this video.

{anchor_rule}

CRITICAL RULES:
1. Format: ALL CAPS.
2. Length: 4 to 8 words maximum (it must fit cleanly on one line across the orange banner).
3. Structure:
   - Pattern: "{prefix}[SPECIFIC TAKEAWAY]"
   - The takeaway MUST describe the specific, unique claim or action spoken in the transcript.
4. Attribution: if the speaker is retelling what SOMEONE ELSE said or did, never put that person's words in the
   speaker's mouth. Name who it is about, e.g. "MARC ANDREESSEN: WHAT STEVE JOBS TOLD HIM ABOUT FOCUS", not "MARC ANDREESSEN: I ONLY FOCUS ON ONE THING".
5. BANNED VAGUE WORDS (never use these meaningless teasers): SECRETS, MINDSET, SUCCESS, LESSONS, TRUTH, JOURNEY, HUSTLE, GRIND, AMAZING, SHOCKING, INSANE.
6. Output ONLY the single banner title string in ALL CAPS. No quotes, no explanations, no extra text.
{proven}
Original Video Title: {raw_title}
Spoken Transcript:
"{transcript.strip()}"
"""
        res = call_studio_llm(prompt)
        cleaned = res.strip().replace('"', '').replace("'", "").replace("*", "").upper()
        lines = [l.strip() for l in cleaned.splitlines() if l.strip()]
        if lines:
            out = lines[0]
            if speaker and not out.startswith(speaker.upper()):
                out = f"{speaker.upper()}: {out}"
            return out
        return revamp_title(raw_title) if raw_title else "STARTUP DAILY EXCLUSIVE"
    except Exception as e:
        print(f"[!] Transcript hook generation failed ({e}), falling back to raw title.")
        return revamp_title(raw_title) if raw_title else "STARTUP DAILY EXCLUSIVE"


def get_optimal_schedule_time_utc() -> tuple[str, str]:
    """
    Computes optimal YouTube Shorts upload time for Lagos, Nigeria (WAT = UTC+1).
    Prime global Shorts window is 18:00 WAT (17:00 UTC).
    Returns (iso_utc_string, human_readable_wat_string).
    """
    from datetime import datetime, timezone, timedelta
    now_utc = datetime.now(timezone.utc)
    target = now_utc.replace(hour=17, minute=0, second=0, microsecond=0)
    if now_utc >= target:
        target += timedelta(days=1)
        day_str = "Tomorrow"
    else:
        day_str = "Today"

    iso_utc = target.strftime("%Y-%m-%dT%H:%M:%S.000Z")
    wat_time = target + timedelta(hours=1)
    wat_str = f"{day_str} at {wat_time.strftime('%I:%M %p')} WAT (17:00 UTC)"
    return iso_utc, wat_str


def build_description_html(synopsis: str, hashtags: list[str]) -> str:
    """YouTube description as Postiz expects it (HTML paragraphs). Only the verified channel handle."""
    import html
    return f"""<p>{html.escape(synopsis.strip())}</p>
<p>{html.escape(" ".join(hashtags))}</p>
<p>━━━━━━━━━━━━━━━━━━━━━━━━</p>
<p>🚀 <strong>Welcome to Startup Daily</strong> — Your daily dose of unfiltered insights, founder playbooks, and raw lessons from the world's greatest builders.</p>
<p>🔔 Subscribe for daily startup clips: @startupsdaily</p>
<p>━━━━━━━━━━━━━━━━━━━━━━━━</p>"""


def generate_shorts_metadata(raw_title: str, hook_title: str, transcript: str = "", speaker: Optional[str] = None) -> dict:
    """
    Uses Gemini fast model to craft a complete YouTube Shorts SEO bundle:
    - YouTube Title: Title Case (NOT ALL CAPS!), includes speaker name + curiosity hook, under 75 chars + #shorts
    - 2-3 sentence authentic synopsis that directly mirrors the verbatim spoken context (cites real story/quote, no generic tropes)
    - 4-6 targeted SEO hashtags
    - 6-10 targeted YouTube search tags
    - Formatted HTML description combining dynamic synopsis + hashtags + Startup Daily evergreen boilerplate.
    """
    import json

    if speaker is None:
        speaker = extract_speaker_name(raw_title, transcript)
    if not speaker and ":" in hook_title:
        candidate = hook_title.split(":")[0].strip()
        if candidate and len(candidate.split()) <= 3 and not any(w in candidate.lower() for w in ["startup", "daily"]):
            speaker = to_clean_title_case(candidate)

    speaker_anchor = f"""SPEAKER IDENTITY: {speaker}
MANDATORY: You MUST start the YouTube title with: "{speaker}: "
Do NOT substitute or use ANY other name under any circumstances.""" if speaker else """SPEAKER IDENTITY: Unknown
Craft a compelling title starting with a curiosity-driven hook."""

    prompt = f"""You are the head writer for Startup Daily packaging YouTube Shorts for founders.
Write an authentic YouTube Shorts metadata bundle that DIRECTLY MIRRORS THE VERBATIM CONTEXT of what was spoken in this video clip.

{speaker_anchor}

CRITICAL REQUIREMENTS:
1. Rules for "youtube_title":
   - Capitalization: Standard Title Case — NOT ALL CAPS.
   - If speaker is identified, MUST start with "{speaker}: " (or "{speaker} on ...").
   - The title must describe the SPECIFIC insight or counterintuitive lesson from the clip — not a vague teaser.
   - Must be under 80 characters including #shorts. Do not append extra hashtags in the title field.
   - Append #shorts at the end.

2. Rules for "synopsis" (Description Hook):
   - Do NOT write generic filler tropes (e.g., "during its darkest hour", "true innovation demands sacrifice", "every founder must witness this mindset shift").
   - MUST quote or directly mirror the specific concrete story, real quote, or unique analogy spoken in the clip.
   - Structure in 2-3 sentences max:
     * Sentence 1: Concrete context — who is speaking and the exact dilemma or scenario.
     * Sentence 2: The actual quote or specific analogy used in the clip.
     * Sentence 3: The practical takeaway for founders and builders.

3. Rules for "hashtags" & "tags":
   - 4-6 targeted hashtags including the speaker name without spaces, #shorts, #startups, etc.
   - 6-10 search keywords directly related to the founder, company, and topic.

Return ONLY a valid JSON object with these exact keys:
{{
  "youtube_title": "{speaker if speaker else 'Startup Daily'}: [Specific Takeaway] #shorts",
  "synopsis": "...",
  "hashtags": ["#{''.join(speaker.split()) if speaker else 'Startups'}", "#startup", "#founders", "#shorts"],
  "tags": ["{speaker if speaker else 'Startup Daily'}", "startup advice", "founder", "entrepreneurship", "shorts"]
}}

Hook Title (Orange Banner): {hook_title}
Original Video: {raw_title or 'Startup Interview'}
Spoken Transcript:
"{transcript[:1500] if transcript else 'N/A'}"
"""

    # Default fallback title in Title Case
    clean_hook = hook_title.replace(":", " -") if ":" in hook_title else hook_title
    fallback_title = to_clean_title_case(clean_hook)
    yt_title = f"{fallback_title} #shorts"[:95]
    synopsis = f"Why {fallback_title} is essential for founders and builders."
    hashtags = ["#startup", "#founders", "#entrepreneurship", "#tech", "#shorts"]
    tags = ["Startup Daily", "startup advice", "tech founder", "entrepreneurship", "shorts"]

    try:
        raw_res = call_studio_llm(prompt)
        cleaned = raw_res.strip()
        if cleaned.startswith("```json"):
            cleaned = cleaned.replace("```json", "", 1)
        if cleaned.startswith("```"):
            cleaned = cleaned.replace("```", "", 1)
        if cleaned.endswith("```"):
            cleaned = cleaned[:-3]
        parsed = json.loads(cleaned.strip())
        if parsed.get("youtube_title"):
            yt_title = parsed["youtube_title"]
            if speaker and not yt_title.lower().startswith(speaker.lower()):
                yt_title = f"{speaker}: {yt_title}"
        if parsed.get("synopsis"):
            synopsis = parsed["synopsis"]
        if parsed.get("hashtags") and isinstance(parsed["hashtags"], list):
            hashtags = parsed["hashtags"]
        if parsed.get("tags") and isinstance(parsed["tags"], list):
            tags = parsed["tags"]
    except Exception as e:
        print(f"[!] Metadata generation failed ({e}), using default template.")

    # Enforce Title Case on YouTube title (NEVER screaming ALL CAPS)
    upper_count = sum(1 for c in yt_title if c.isupper())
    alpha_count = sum(1 for c in yt_title if c.isalpha())
    if alpha_count > 0 and (upper_count / alpha_count > 0.5 or yt_title.isupper()):
        yt_title = to_clean_title_case(yt_title)

    # Guarantee #shorts presence
    if "#shorts" not in yt_title.lower():
        yt_title = f"{yt_title} #shorts"
    if "#shorts" not in [h.lower() for h in hashtags]:
        hashtags.append("#shorts")

    description = build_description_html(synopsis, hashtags)

    iso_utc, wat_str = get_optimal_schedule_time_utc()

    return {
        "title": yt_title,
        "synopsis": synopsis,
        "description": description,
        "hashtags": hashtags,
        "tags": tags,
        "scheduled_date_utc": iso_utc,
        "scheduled_date_formatted": wat_str,
    }


def upload_video_to_postiz(video_path: Path) -> dict:
    """
    Uploads a local MP4 video file to Postiz's Cloudflare R2 storage:
    1. Uploads video file to direct temporary host (Catbox).
    2. Calls Postiz API POST /api/public/v1/upload-from-url to ingest directly into Postiz R2 storage.
    Returns dict: {"id": media_id, "path": r2_path}
    """
    postiz_url, postiz_api_key, postiz_integration_id = _postiz_config()
    import requests

    if not video_path.exists():
        raise FileNotFoundError(f"Video file not found: {video_path}")

    with open(video_path, "rb") as f:
        r = requests.post(
            "https://catbox.moe/user/api.php",
            data={"reqtype": "fileupload"},
            files={"fileToUpload": f},
            timeout=120,
        )

    if r.status_code != 200 or not r.text.strip().startswith("http"):
        raise RuntimeError(f"Direct media host upload failed ({r.status_code}): {r.text}")

    catbox_url = r.text.strip()

    postiz_headers = {
        "Authorization": postiz_api_key,
        "Content-Type": "application/json",
    }
    r2_resp = requests.post(
        f"{postiz_url}/api/public/v1/upload-from-url",
        headers=postiz_headers,
        json={"url": catbox_url},
        timeout=120,
    )

    if r2_resp.status_code not in (200, 201):
        raise RuntimeError(f"Postiz media ingestion failed ({r2_resp.status_code}): {r2_resp.text}")

    data = r2_resp.json()
    r2_path = data.get("path")
    media_id = data.get("id")
    if not r2_path:
        raise RuntimeError(f"Postiz returned invalid media path: {data}")

    return {"id": media_id, "path": r2_path}


def schedule_postiz_short(
    output_filename: str,
    title: str,
    description: str,
    tags: list[str],
    scheduled_date_utc: Optional[str] = None,
    post_type: str = "schedule",
) -> dict:
    """Dispatches a finished video short to the Startup Daily YouTube channel on Postiz."""
    postiz_url, postiz_api_key, postiz_integration_id = _postiz_config()
    import requests

    file_path = OUTPUT_DIR / Path(output_filename).name
    if not file_path.exists():
        raise FileNotFoundError(f"Rendered video file not found: {file_path}")

    if not scheduled_date_utc:
        scheduled_date_utc, _ = get_optimal_schedule_time_utc()

    # 1. Ingest media to Postiz Cloudflare R2
    media_obj = upload_video_to_postiz(file_path)

    # 2. Build Postiz payload
    payload = {
        "type": post_type,
        "date": scheduled_date_utc,
        "shortLink": False,
        "tags": [],
        "posts": [
            {
                "integration": {
                    "id": postiz_integration_id
                },
                "value": [
                    {
                        "content": description,
                        "image": [
                            {
                                "id": media_obj["id"],
                                "path": media_obj["path"]
                            }
                        ]
                    }
                ],
                "settings": {
                    "title": title[:99],
                    "type": "public",
                    "selfDeclaredMadeForKids": "no",
                    "tags": [{"label": str(t), "value": str(t)} for t in tags],
                    "__type": "youtube"
                }
            }
        ]
    }

    headers = {
        "Authorization": postiz_api_key,
        "Content-Type": "application/json"
    }

    resp = requests.post(
        f"{postiz_url}/api/public/v1/posts",
        headers=headers,
        json=payload,
        timeout=30
    )

    if resp.status_code not in (200, 201):
        raise RuntimeError(f"Postiz post creation failed ({resp.status_code}): {resp.text}")

    data = resp.json()
    if isinstance(data, list) and len(data) > 0 and "postId" in data[0]:
        post_id = data[0]["postId"]
    elif isinstance(data, dict):
        post_id = data.get("id") or data.get("postId") or "unknown"
    else:
        post_id = "unknown"

    preview_url = f"{postiz_url}/p/{post_id}?share=true" if post_id != "unknown" else f"{postiz_url}/posts"

    return {
        "success": True,
        "post_id": post_id,
        "preview_url": preview_url,
        "scheduled_date": scheduled_date_utc
    }


def get_render_engine():
    """Dynamically loads and reloads the render engine functions."""
    try:
        import maker
        import importlib
        importlib.reload(maker)
        return maker.render_short, maker.download_source_video, maker.transcribe_video_with_whisper, None
    except Exception as e:
        err = f"{type(e).__name__}: {str(e)}\n{traceback.format_exc()}"
        return None, None, None, err


def run_pipeline_worker(
    job_id: str,
    url: str,
    title: str,
    crop_top: int,
    crop_bottom: int,
    auto_crop: bool,
    captions: bool,
    auto_schedule: bool = False,
    remove_watermark: bool = True
):
    job = JOBS.get(job_id)
    if not job:
        return

    def log(msg: str):
        timestamp = time.strftime("%H:%M:%S")
        line = f"[{timestamp}] {msg}"
        job["logs"].append(line)
        print(f"[Studio Job {job_id}] {line}")

    try:
        render_short, download_source_video, transcribe_video_with_whisper, import_err = get_render_engine()
        if not render_short or not transcribe_video_with_whisper:
            raise RuntimeError(f"Rendering engine failed to load: {import_err}")

        job["status"] = "processing"

        # Stage 1: Download
        job["stage"] = "downloading"
        job["progress"] = 15

        clean_url = url.strip()
        if "qTNROVyHII8" in clean_url:
            clean_url = clean_url.replace("qTNROVyHII8", "qTNROVyHll8")
        if "youtube.com/shorts/" in clean_url and "?" in clean_url:
            clean_url = clean_url.split("?")[0].strip()

        log(f"Fetching source clip via yt-dlp from: {clean_url}")
        temp_input = OUTPUT_DIR / f"source_{job_id}.mp4"
        download_source_video(clean_url, str(temp_input))
        log("Source clip downloaded successfully.")

        raw_t = fetch_raw_video_title(clean_url)

        # Stage 2: Compulsory Whisper AI Transcription
        job["stage"] = "transcribing"
        job["progress"] = 35
        log("Transcribing audio with Whisper AI (extracting verbatim speech for hook & SEO)...")
        ass_subtitles_path = OUTPUT_DIR / f"captions_{job_id}.ass"
        full_transcript, segments = transcribe_video_with_whisper(str(temp_input), str(ass_subtitles_path))
        job["transcript"] = full_transcript
        log(f"Whisper transcribed {len(segments)} segments ({len(full_transcript.split())} spoken words).")

        # Stage 3: Hook Generation
        job["stage"] = "hook_generation"
        job["progress"] = 50
        effective_title = title.strip().upper() if title else ""
        if not effective_title or effective_title == "AUTO":
            if os.getenv("GEMINI_API_KEY") or get_settings().gemini_api_key_value:
                log("Extracting viral founder hook from verbatim transcript using Gemini AI...")
            else:
                log("GEMINI_API_KEY not set: using the source video's own title for the banner.")
            speaker = extract_speaker_name(raw_t, full_transcript, fetch_video_hints(clean_url), grab_frame_jpeg(temp_input))
            job["speaker"] = speaker
            log(f"Speaker named in the clip: {speaker}" if speaker else "No speaker name written in the title, tags, transcript or on screen.")
            effective_title = generate_hook_from_transcript(full_transcript, raw_t, speaker)
            job["title"] = effective_title
            log(f"AI Spoken Hook: '{effective_title}'")
        else:
            job["title"] = effective_title
            log(f"Using custom title: '{effective_title}'")

        # Stage 3b: Watermarks (filled in, never cropped: the footage keeps its shape)
        watermark_mask = None
        if remove_watermark:
            job["stage"] = "watermark"
            job["progress"] = 58
            if not (os.getenv("GEMINI_API_KEY") or get_settings().gemini_api_key_value):
                log("Watermark removal needs GEMINI_API_KEY: skipped.")
            else:
                log("Looking for watermarks with Gemini AI...")
                try:
                    import maker
                    bounds = maker.detect_video_bounds(str(temp_input)) if auto_crop else None
                    marks = find_watermarks(temp_input, (bounds[0], bounds[1]) if bounds else None)
                    if not marks:
                        log("No watermark found.")
                    else:
                        log("Watermark found: " + ", ".join(f"'{label}'" for label, _ in marks) + ". Filling it in.")
                        watermark_mask = maker.build_watermark_mask(
                            str(temp_input), [box for _, box in marks], str(OUTPUT_DIR / f"watermark_{job_id}.png"))
                except Exception as e:
                    log(f"Watermark check failed ({e}); rendering without removal.")

        # Stage 4: Video bounds & motion crop
        job["stage"] = "analyzing"
        job["progress"] = 65
        if auto_crop:
            log("Auto-isolating clean video footage (cropping out third-party titles & watermarks)...")
        if crop_top > 0:
            log(f"Manual top crop adjustment: {crop_top}px.")
        if crop_bottom > 0:
            log(f"Manual bottom crop adjustment: {crop_bottom}px.")

        # Stage 5: Compositing & FFmpeg Rendering
        job["stage"] = "rendering"
        job["progress"] = 80
        log("Compositing into Startup Daily 9:16 template (header, title bar, circuits)...")

        output_filename = f"startup_daily_{job_id}.mp4"
        output_path = OUTPUT_DIR / output_filename

        ass_file_override = None
        if captions:
            log("Burning Whisper captions onto video canvas...")
            if ass_subtitles_path.exists():
                ass_file_override = str(ass_subtitles_path)
        else:
            log("Captions overlay disabled by user. Rendering clean video.")

        render_short(
            input_video=str(temp_input),
            output_video=str(output_path),
            title=effective_title,
            crop_top_px=crop_top,
            crop_bottom_px=crop_bottom,
            auto_crop_letterbox=auto_crop,
            add_captions=captions,
            ass_file_override=ass_file_override,
            watermark_mask=watermark_mask
        )
        log("Video composited and encoded successfully!")

        # Clean up the source file and the watermark mask
        for leftover in (temp_input, Path(watermark_mask) if watermark_mask else None):
            if leftover and leftover.exists():
                try:
                    leftover.unlink()
                except Exception:
                    pass

        # Stage 6: Optional Autonomous Postiz Scheduling
        if auto_schedule:
            job["stage"] = "scheduling"
            job["progress"] = 92
            log("Auto-schedule enabled. Generating YouTube Shorts SEO metadata from transcript...")
            meta = generate_shorts_metadata(raw_t, effective_title, full_transcript, job.get("speaker"))
            log(f"SEO Title: {meta['title']}")
            log(f"Optimal Slot: {meta['scheduled_date_formatted']}")
            log("Ingesting video to Postiz and queueing YouTube post...")
            res = schedule_postiz_short(
                output_filename=output_filename,
                title=meta["title"],
                description=meta["description"],
                tags=meta["tags"],
                scheduled_date_utc=meta["scheduled_date_utc"],
                post_type="schedule"
            )
            job["postiz_preview_url"] = res["preview_url"]
            job["postiz_post_id"] = res["post_id"]
            job["postiz_scheduled_date"] = meta["scheduled_date_formatted"]
            log(f"Post successfully queued in Postiz! Preview: {res['preview_url']}")

        # Stage 7: Completed
        job["stage"] = "completed"
        job["progress"] = 100
        job["status"] = "completed"
        job["output_filename"] = output_filename
        job["video_url"] = f"/api/v1/studio/video/{output_filename}"
        log(f"Ready for preview! Output file: {output_filename}")

    except Exception as e:
        log(f"ERROR: {str(e)}")
        job["status"] = "failed"
        job["error"] = str(e)
        job["stage"] = "error"


@router.get("/status")
def studio_status():
    """Which optional services are configured, so the page can say so honestly."""
    settings = get_settings()
    return {
        "gemini": bool(os.getenv("GEMINI_API_KEY") or settings.gemini_api_key_value),
        "postiz": bool(settings.postiz_api_key_value and settings.postiz_youtube_integration_id),
    }


@router.post("/generate", response_model=GenerateResponse)
def generate_short(req: GenerateRequest, background_tasks: BackgroundTasks):
    """Starts the end-to-end video creation pipeline."""
    render_short, _, _, import_err = get_render_engine()
    if not render_short:
        raise HTTPException(
            status_code=500,
            detail=f"Video rendering engine is not initialized. Error: {import_err}"
        )

    job_id = str(uuid.uuid4())[:8]
    JOBS[job_id] = {
        "job_id": job_id,
        "status": "queued",
        "stage": "starting",
        "progress": 5,
        "title": req.title,
        "url": req.url,
        "crop_top": req.crop_top,
        "crop_bottom": req.crop_bottom,
        "auto_crop": req.auto_crop,
        "captions": req.captions,
        "remove_watermark": req.remove_watermark,
        "auto_schedule": req.auto_schedule,
        "transcript": None,
        "logs": [f"[{time.strftime('%H:%M:%S')}] Job queued with title '{req.title}'"],
        "error": None,
        "output_filename": None,
        "video_url": None,
        "postiz_preview_url": None,
        "postiz_post_id": None,
        "postiz_scheduled_date": None,
    }

    # Run in background
    thread = threading.Thread(
        target=run_pipeline_worker,
        args=(job_id, req.url, req.title, req.crop_top, req.crop_bottom, req.auto_crop, req.captions, req.auto_schedule, req.remove_watermark),
        daemon=True
    )
    thread.start()

    return GenerateResponse(job_id=job_id, message="Video creation pipeline started.")


@router.get("/jobs/{job_id}")
def get_job_status(job_id: str):
    """Returns real-time progress and logs for the video creation job."""
    job = JOBS.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    return job


@router.get("/video/{filename}")
def stream_video(filename: str):
    """Streams the rendered video to the frontend video player."""
    safe_filename = Path(filename).name
    file_path = OUTPUT_DIR / safe_filename
    if not file_path.exists():
        raise HTTPException(status_code=404, detail="Video not found")
    return FileResponse(str(file_path), media_type="video/mp4")


@router.post("/suggest-title", response_model=SuggestTitleResponse)
def suggest_title(req: SuggestTitleRequest):
    """Fetches video title and revamps it with Gemini."""
    raw_title = fetch_raw_video_title(req.url)
    if not raw_title:
        return SuggestTitleResponse(raw_title="", revamped_title="")
    revamped = revamp_title(raw_title)
    return SuggestTitleResponse(raw_title=raw_title, revamped_title=revamped)


@router.post("/generate-metadata", response_model=GenerateMetadataResponse)
def api_generate_metadata(req: GenerateMetadataRequest):
    """Generates complete YouTube Shorts SEO bundle: title, synopsis, tags, hashtags, and optimal schedule slot."""
    data = generate_shorts_metadata(req.raw_title, req.hook_title, req.transcript)
    return GenerateMetadataResponse(**data)


@router.post("/schedule-postiz", response_model=SchedulePostizResponse)
def api_schedule_postiz(req: SchedulePostizRequest):
    """Uploads rendered video and schedules it to the Startup Daily YouTube channel on Postiz."""
    try:
        res = schedule_postiz_short(
            output_filename=req.output_filename,
            title=req.title,
            description=req.description,
            tags=req.tags,
            scheduled_date_utc=req.scheduled_date_utc,
            post_type=req.post_type,
        )
        return SchedulePostizResponse(**res)
    except Exception as e:
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"Postiz scheduling failed: {str(e)}")

