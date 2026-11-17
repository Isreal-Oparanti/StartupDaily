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

from app.core.auth import CurrentUser, require_current_user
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

def require_studio_owner(current_user: CurrentUser = Depends(require_current_user)) -> CurrentUser:
    """Studio is a personal tool: only the configured owner emails may use it.

    Anyone else gets 404, so the tool's existence isn't advertised.
    """
    if current_user.email.strip().lower() not in get_settings().studio_owner_emails:
        raise HTTPException(status_code=404, detail="Not found.")
    return current_user


router = APIRouter(dependencies=[Depends(require_studio_owner)])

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
        cmd = ["yt-dlp", "--no-warnings", "--get-title", clean_url]
        res = subprocess.run(cmd, capture_output=True, encoding="utf-8", errors="replace", timeout=30)
        if res.returncode == 0 and res.stdout.strip():
            return res.stdout.strip()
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


def call_studio_llm(prompt: str, system_prompt: str = "") -> str:
    """
    Executes an LLM call for YouTube Studio Automation.
    Prioritizes Google Gemini (gemini-2.0-flash) via Google AI Studio's 100% free tier
    to protect and conserve Crowscap's Qwen product tokens.
    Gracefully falls back to Qwen if Gemini is not configured or encounters an issue.
    """
    from app.core.config import get_settings
    settings = get_settings()
    gemini_key = os.getenv("GEMINI_API_KEY") or settings.gemini_api_key_value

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
            print(f"[!] Gemini studio engine failed ({e}), falling back to Qwen...")

    # Fallback to Qwen
    from app.ai.qwen_client import QwenClient
    qwen = QwenClient()
    full_prompt = f"{system_prompt}\n\n{prompt}" if system_prompt else prompt
    return qwen.chat_once(full_prompt)


def extract_speaker_name(raw_title: str, transcript: str = "") -> str:
    """
    Extracts the verified speaker or founder name from the video title or opening transcript.
    Returns clean Name (e.g. 'Naval Ravikant', 'Elon Musk') or '' if none identified.
    """
    if not raw_title and not transcript:
        return ""

    prompt = f"""Identify the real person, founder, CEO, or guest who is speaking or is the primary subject of this video.
Video Title: "{raw_title}"
Spoken Audio Snippet: "{transcript[:300] if transcript else ''}"

Rules:
1. If a specific real person is named in the title (e.g. "Naval Ravikant", "Elon Musk", "Palmer Luckey"), return ONLY their full name.
2. If NO real person is named, return "NONE".
3. Return ONLY the name or "NONE", with no explanation, no quotation marks, and no extra words."""
    try:
        res = call_studio_llm(prompt)
        cleaned = res.strip().replace('"', '').replace("'", "").replace("*", "").strip()
        if cleaned.upper() in ["NONE", "N/A", "UNKNOWN", "NO", "NONE."]:
            return ""
        words = cleaned.split()
        if 1 <= len(words) <= 4 and not any(w in cleaned.lower() for w in ["video", "short", "daily", "founder", "startup", "exclusive"]):
            return " ".join(w.capitalize() for w in words)
    except Exception as e:
        print(f"[!] Speaker extraction failed: {e}")
    return ""


def revamp_title_with_qwen(raw_title: str) -> str:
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


def generate_hook_from_transcript(transcript: str, raw_title: str = "") -> str:
    """
    Uses Gemini fast model to extract a punchy, high-retention orange banner hook
    anchored with the founder/speaker's verified name directly from the spoken transcript and raw title.
    """
    if not transcript or not transcript.strip():
        return revamp_title_with_qwen(raw_title) if raw_title else "STARTUP DAILY EXCLUSIVE"

    speaker = extract_speaker_name(raw_title, transcript)
    prefix = f"{speaker.upper()}: " if speaker else ""
    anchor_rule = f"""SPEAKER IDENTITY (LOCKED): {speaker}
MANDATORY: You MUST start the banner title with: "{speaker.upper()}: "
Do NOT substitute, invent, or use ANY other name under any circumstances.""" if speaker else """SPEAKER IDENTITY: Unknown / None
Craft a punchy hook starting with "STARTUP DAILY: " or a strong action verb."""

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
4. BANNED VAGUE WORDS (never use these meaningless teasers): SECRETS, MINDSET, SUCCESS, LESSONS, TRUTH, JOURNEY, HUSTLE, GRIND, AMAZING, SHOCKING, INSANE.
5. Output ONLY the single banner title string in ALL CAPS. No quotes, no explanations, no extra text.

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
        return revamp_title_with_qwen(raw_title) if raw_title else "STARTUP DAILY EXCLUSIVE"
    except Exception as e:
        print(f"[!] Transcript hook generation failed ({e}), falling back to raw title.")
        return revamp_title_with_qwen(raw_title) if raw_title else "STARTUP DAILY EXCLUSIVE"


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


def generate_shorts_metadata(raw_title: str, hook_title: str, transcript: str = "") -> dict:
    """
    Uses Gemini fast model to craft a complete YouTube Shorts SEO bundle:
    - YouTube Title: Title Case (NOT ALL CAPS!), includes speaker name + curiosity hook, under 75 chars + #shorts
    - 2-3 sentence authentic synopsis that directly mirrors the verbatim spoken context (cites real story/quote, no generic tropes)
    - 4-6 targeted SEO hashtags
    - 6-10 targeted YouTube search tags
    - Formatted HTML description combining dynamic synopsis + hashtags + Startup Daily evergreen boilerplate.
    """
    import json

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
        print(f"[!] Qwen metadata generation failed ({e}), using default template.")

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

    hashtags_str = " ".join(hashtags)
    description = f"""<p>{synopsis}</p>
<p>{hashtags_str}</p>
<p>━━━━━━━━━━━━━━━━━━━━━━━━</p>
<p>🚀 <strong>Welcome to Startup Daily</strong> — Your daily dose of unfiltered insights, founder playbooks, and raw lessons from the world's greatest builders.</p>
<p>🔔 Subscribe for daily startup clips: @startupsdaily</p>
<p>🌐 Website: https://startupdaily.com</p>
<p>📱 Follow on X / Instagram: @startupsdaily</p>
<p>━━━━━━━━━━━━━━━━━━━━━━━━</p>"""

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
    auto_schedule: bool = False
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
            active_engine = "Gemini AI (100% Free)" if (os.getenv("GEMINI_API_KEY") or get_settings().gemini_api_key_value) else "Qwen AI"
            log(f"Extracting viral founder hook from verbatim transcript using {active_engine}...")
            effective_title = generate_hook_from_transcript(full_transcript, raw_t)
            job["title"] = effective_title
            log(f"AI Spoken Hook: '{effective_title}'")
        else:
            job["title"] = effective_title
            log(f"Using custom title: '{effective_title}'")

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
            ass_file_override=ass_file_override
        )
        log("Video composited and encoded successfully!")

        # Clean up source file
        if temp_input.exists():
            try:
                temp_input.unlink()
            except Exception:
                pass

        # Stage 6: Optional Autonomous Postiz Scheduling
        if auto_schedule:
            job["stage"] = "scheduling"
            job["progress"] = 92
            log("Auto-schedule enabled. Generating YouTube Shorts SEO metadata from transcript...")
            meta = generate_shorts_metadata(raw_t, effective_title, full_transcript)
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
        args=(job_id, req.url, req.title, req.crop_top, req.crop_bottom, req.auto_crop, req.captions, req.auto_schedule),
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
    """Fetches video title and revamps it using Qwen fast model."""
    raw_title = fetch_raw_video_title(req.url)
    if not raw_title:
        return SuggestTitleResponse(raw_title="", revamped_title="")
    revamped = revamp_title_with_qwen(raw_title)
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

