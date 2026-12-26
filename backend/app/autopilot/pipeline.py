"""
What the autopilot does, step by step:

  run_daily    research the watched channels -> make N Shorts -> one email with review links
  make_item    proven Short -> find the full original -> cut that moment in HD (or clean up the
               Short when there is no original) -> banner, captions, watermarks, logo -> review
  revise_item  the owner's change request, turned into edits by Gemini, then back to review
  approve_item schedule on Postiz in the next free posting slot
  reject_item  keep the reason so later picks avoid the same mistake
"""

import json
import re
import shutil
import subprocess
import sys
import threading
import time
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional

import requests

from app.api.v1 import studio
from app.autopilot import hub, mailer, original, research, store
from app.core.config import get_settings

import maker  # noqa: E402  (studio put scripts/startup_daily on sys.path)

WORK_DIR = studio.OUTPUT_DIR / "autopilot"
RUN_LOCK = threading.Lock()
YTDLP_UPDATE_EVERY = timedelta(days=7)
NET_WAIT_SECONDS = 15 * 60        # after waking, Wi-Fi can take minutes to come back
NET_TRIES = 3                     # a run cut off by the internet is tried this many times a day
NET_RETRY_GAP = timedelta(minutes=20)
WHISPER_MODEL = "small.en"  # already on this laptop; more accurate than "base" for names


class Duplicate(Exception):
    pass


# ---------- helpers ----------

def has_gemini() -> bool:
    return bool(get_settings().gemini_api_key_value)


def llm(prompt: str) -> str:
    return studio.call_studio_llm(prompt)


def local_tz() -> timezone:
    return timezone(timedelta(hours=get_settings().utc_offset_hours))


def local_today() -> str:
    return datetime.now(local_tz()).strftime("%Y-%m-%d")


def iso_z(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def human_time(iso: str) -> str:
    dt = datetime.strptime(iso[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc).astimezone(local_tz())
    return dt.strftime("%a %d %b, %I:%M %p").replace(" 0", " ") + " WAT"


def mmss(seconds: float) -> str:
    seconds = int(seconds)
    return f"{seconds // 3600}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}" if seconds >= 3600 else f"{seconds // 60}:{seconds % 60:02d}"


def item_logger(item: dict) -> Callable[[str], None]:
    def log(msg: str) -> None:
        item.setdefault("log", []).append(f"[{time.strftime('%H:%M:%S')}] {msg}")
        item["log"] = item["log"][-200:]
        print(f"[autopilot {item['id']}] {msg}")
        store.save_item(item)
    return log


def slot_times() -> list[tuple[int, int]]:
    out = []
    for part in get_settings().post_slots.split(","):
        m = re.match(r"^\s*(\d{1,2}):(\d{2})\s*$", part)
        if m:
            out.append((int(m.group(1)), int(m.group(2))))
    return sorted(out) or [(18, 0)]


def next_free_slot(now: Optional[datetime] = None, taken: Optional[set[str]] = None) -> datetime:
    """The next posting time (from POST_SLOTS, WAT) that is at least 20 minutes away and not already used."""
    now = now or datetime.now(timezone.utc)
    if taken is None:
        taken = {i.get("scheduled_at") for i in store.list_items(["scheduled", "scheduling"], limit=1000)}
    tz = local_tz()
    first_day = now.astimezone(tz).date()
    for d in range(0, 365):
        day = first_day + timedelta(days=d)
        for hh, mm in slot_times():
            slot = datetime(day.year, day.month, day.day, hh, mm, tzinfo=tz)
            if slot < now + timedelta(minutes=20) or iso_z(slot) in taken:
                continue
            return slot.astimezone(timezone.utc)
    raise RuntimeError("No free posting slot in the next year")


def download_short(video_id: str, out: Path, log: Callable[[str], None]) -> Path:
    res = original.run_ytdlp(
        ["--format", "bv*[ext=mp4]+ba[ext=m4a]/b[ext=mp4]/best", "--merge-output-format", "mp4",
         "--output", str(out), "--force-overwrites", "--no-playlist", "--retries", "3",
         f"https://www.youtube.com/shorts/{video_id}"], original.VIDEO_ROUTES, timeout=900, log=log)
    if res.returncode != 0 or not out.exists():
        lines = [l for l in (res.stderr or "").splitlines() if "ERROR" in l]
        raise RuntimeError("Could not download the Short: " + (lines[-1] if lines else "unknown error"))
    return out


CAPTION_CHECK = ("Does this video frame show burned-in subtitles or captions of the speech "
                 "(lines of text transcribing what is being said)? Answer only YES or NO.")


def has_burned_captions(video: Path) -> bool:
    for at in (0.35, 0.65):
        frame = studio.grab_frame_jpeg(video, at)
        if not frame:
            continue
        try:
            if studio.call_studio_llm(CAPTION_CHECK, image_jpeg=frame).strip().upper().startswith("YES"):
                return True
        except Exception:
            return True  # unsure: don't risk two sets of captions
    return False


def find_duplicate(orig: dict, item_id: str) -> Optional[dict]:
    """Another item already cut from the same part of the same original video."""
    for other in store.list_items(limit=1000):
        o = other.get("original")
        if other["id"] == item_id or other.get("mode") != "original" or not o or o["video_id"] != orig["video_id"]:
            continue
        overlap = min(o["end"], orig["end"]) - max(o["start"], orig["start"])
        if overlap > 0.3 * min(o["end"] - o["start"], orig["end"] - orig["start"]):
            return other
    return None


def clip_height(path: str) -> int:
    try:
        out = subprocess.check_output(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                                       "stream=height", "-of", "csv=p=0", path], text=True)
        return int(out.strip().splitlines()[0])
    except Exception:
        return 0


def clip_duration(path: str) -> float:
    out = subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                                   "-of", "csv=p=0", path], text=True)
    return float(out.strip())


# ---------- making ----------

def transcribe(item: dict, log: Callable[[str], None]) -> str:
    ass = WORK_DIR / item["id"] / f"captions_v{item['version']}.ass"
    log("Transcribing with Whisper (for the banner, title and captions)...")
    # Names in the titles and the Short's description help Whisper spell them (e.g. "#NicolaiTangen").
    source = store.get_source(item.get("source_id") or "") or {}
    hint = ". ".join(x for x in (item.get("source_title"), (item.get("original") or {}).get("title"), item.get("speaker"),
                                 (source.get("description") or "")[:200]) if x)
    text, segments = maker.transcribe_video_with_whisper(item["clip_path"], str(ass), model_name=WHISPER_MODEL,
                                                         initial_prompt=hint or None)
    item["transcript"] = text
    item["segments"] = [[round(s["start"], 1), round(s["end"], 1), s["text"].strip()] for s in segments]
    # Short phrases with their start time, so "start when he says X" lands within a second.
    words = [(w["word"].strip(), float(w["start"])) for s in segments for w in (s.get("words") or []) if w.get("word", "").strip()]
    item["phrases"] = [[round(words[i][1], 1), " ".join(w for w, _ in words[i:i + 5])] for i in range(0, len(words), 5)]
    item["ass_path"] = str(ass)
    return text


def _filled_frame(clip: str, mask: str, at: float, rows: Optional[tuple[int, int]]) -> Optional[bytes]:
    """One frame of the footage with the watermark fill applied, exactly as the render does it, as JPEG."""
    import tempfile
    dur = clip_duration(clip)
    with tempfile.TemporaryDirectory() as td:
        if rows:
            rows = maker.even_rows(*rows)
            fill = maker.crop_watermark_mask(mask, rows[0], rows[1], str(Path(td) / "mask.png"))
            vf = f"crop=iw:{rows[1] - rows[0]}:0:{rows[0]}," + (f"removelogo=f='{maker._ffpath(fill)}'," if fill else "")
        else:
            vf = f"removelogo=f='{maker._ffpath(mask)}',"
        res = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{dur * at:.2f}", "-i", clip, "-vframes", "1",
                              "-vf", vf + "scale=720:-2", "-f", "image2", "-c:v", "mjpeg", "pipe:1"],
                             capture_output=True, timeout=60)
    return res.stdout or None


def check_fill(clip: str, mask: str, boxes: list, rows: Optional[tuple[int, int]], log: Callable[[str], None]) -> list:
    """
    Looks at the cleaned frames again and returns the areas where Gemini still sees a mark (its
    first box was off, or the logo is animated); the caller fills those whole areas.
    """
    from PIL import Image, ImageDraw
    w, h = Image.open(mask).size
    y0, y1 = rows if rows else (0, h)
    leftovers = []
    for at in (0.12, 0.5, 0.88):
        frame = _filled_frame(clip, mask, at, rows)
        if not frame:
            continue
        for mark in studio._ask_watermark_boxes(frame):
            ymin, xmin, ymax, xmax = mark["box_2d"]
            box = (int(xmin * w / 1000), y0 + int(ymin * (y1 - y0) / 1000), int(xmax * w / 1000), y0 + int(ymax * (y1 - y0) / 1000))
            for ob in boxes:
                if box[0] < ob[2] and ob[0] < box[2] and box[1] < ob[3] and ob[1] < box[3]:
                    leftovers.append((min(box[0], ob[0]), min(box[1], ob[1]), max(box[2], ob[2]), max(box[3], ob[3])))
    if not leftovers:
        log("Checked the cleaned frames: no watermark left.")
    return leftovers


def fill_whole_area(mask: str, areas: list) -> None:
    from PIL import Image, ImageDraw
    img = Image.open(mask).convert("L")
    w, h = img.size
    draw = ImageDraw.Draw(img)
    for x0, y0b, x1, y1b in areas:
        draw.rectangle((max(4, x0 - 6), max(4, y0b - 6), min(w - 5, x1 + 6), min(h - 5, y1b + 6)), fill=255)
    img.save(mask)


def _frame_size(clip: str) -> tuple[int, int]:
    out = subprocess.check_output(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                                   "stream=width,height", "-of", "csv=p=0", clip], text=True)
    w, h = (int(v) for v in out.strip().splitlines()[0].split(",")[:2])
    return w, h


def _channel_key(item: dict) -> str:
    src = store.get_source(item.get("source_id") or "") or {}
    return "marks:" + (src.get("channel_id") or item.get("source_channel") or "")


def remember_marks(item: dict, boxes: list, clip: str, rows: Optional[tuple[int, int]]) -> None:
    """Where this repost channel's logo sits, relative to the footage, for when Gemini misses it."""
    w, h = _frame_size(clip)
    r0, r1 = rows if rows else (0, h)
    rel = [[b[0] / w, (b[1] - r0) / (r1 - r0), b[2] / w, (b[3] - r0) / (r1 - r0)] for b in boxes]
    store.kv_set(_channel_key(item), rel)


def remembered_marks(item: dict, clip: str, rows: Optional[tuple[int, int]]) -> list:
    rel = store.kv_get(_channel_key(item), [])
    if not rel:
        return []
    w, h = _frame_size(clip)
    r0, r1 = rows if rows else (0, h)
    return [(int(a * w), r0 + int(b * (r1 - r0)), int(c * w), r0 + int(d * (r1 - r0))) for a, b, c, d in rel]


def render(item: dict, log: Callable[[str], None]) -> None:
    clip, st = item["clip_path"], item["settings"]
    mask, boxes = None, []
    if st.get("remove_watermark", True) and has_gemini():
        try:
            bounds = maker.detect_video_bounds(clip)
            rows = (bounds[0], bounds[1]) if bounds else None
            marks = studio.find_watermarks(Path(clip), rows)
            repost = item.get("mode") == "refurbish"
            if not marks and repost:
                marks = studio.find_watermarks(Path(clip), rows)  # Gemini sometimes misses it; look again
            mask_path = str(WORK_DIR / item["id"] / f"mask_v{item['version']}.png")
            boxes = [b for _, b in marks]
            if marks:
                log("Watermarks found: " + ", ".join(f"'{label}'" for label, _ in marks) + ".")
                if repost:
                    remember_marks(item, boxes, clip, rows)
            elif repost and (known := remembered_marks(item, clip, rows)):
                # Reposters put their logo in the same place on every Short: deal with it there too.
                boxes = known
                log(f"Dealing with {item['source_channel']}'s logo where it usually sits.")
            if boxes:
                mask = maker.build_watermark_mask(clip, boxes, mask_path, require_edges=not marks)
                if mask:
                    log(f"Filling {len(boxes)} watermark(s) from the picture around them.")
                    left = check_fill(clip, mask, boxes, rows, log)
                    if left:
                        fill_whole_area(mask, left)
                        log("Part of a watermark was still visible after filling (an animated logo); filled its whole area.")
                else:
                    log("No watermark found.")
            else:
                log("No watermark found.")
        except Exception as e:
            log(f"Watermark check failed ({e}); rendering without removal.")

    name = f"startup_daily_{item['id']}" + (f"_v{item['version']}" if item["version"] else "") + ".mp4"
    check = name.removesuffix(".mp4") + "_check.jpg"
    log("Rendering in the Startup Daily template...")
    maker.render_short(input_video=clip, output_video=str(studio.OUTPUT_DIR / name), title=item["hook_title"],
                       auto_crop_letterbox=True, add_captions=bool(st.get("captions")),
                       ass_file_override=item.get("ass_path"), watermark_mask=mask, logo_badge=st.get("logo", True),
                       filled_boxes=boxes if mask else None, check_image=str(studio.OUTPUT_DIR / check) if mask else None)
    old, old_check = item.get("output_filename"), item.get("check_image")
    item["output_filename"] = name
    # The logo before/after picture for the review page (only when a logo was removed).
    item["check_image"] = check if mask and (studio.OUTPUT_DIR / check).exists() else None
    if old and old != name:
        (studio.OUTPUT_DIR / old).unlink(missing_ok=True)
    if old_check and old_check != item["check_image"]:
        (studio.OUTPUT_DIR / old_check).unlink(missing_ok=True)


def make_item(src: dict, skip_channels: set[str], item: Optional[dict] = None) -> dict:
    """Makes a new item, or remakes an existing one in place (same id, so links in emails keep working)."""
    fields = dict(
        source_id=src["video_id"], source_url=f"https://www.youtube.com/shorts/{src['video_id']}",
        source_title=src["title"], source_channel=src["channel"], source_views=src["views"],
        source_outlier=round(src["outlier"], 1), source_duration=src["duration"], why=src.get("why", ""),
        mode=None, original=None, settings={"captions": None, "remove_watermark": True, "logo": True})
    if item is None:
        item = store.new_item(**fields, version=0)
    else:
        for key in ("original_unavailable", "clip_start", "clip_end", "clip_height", "hook_title", "meta", "speaker",
                    "segments", "phrases", "transcript", "ass_path", "error", "scheduled_at"):
            item.pop(key, None)
        item.update(fields, status="making", version=item.get("version", 0) + 1)
        shutil.rmtree(WORK_DIR / item["id"], ignore_errors=True)
        store.save_item(item)
    log = item_logger(item)
    work = WORK_DIR / item["id"]
    work.mkdir(parents=True, exist_ok=True)
    try:
        log(f"From {src['channel']}'s Short ({src['views']:,} views, {src['outlier']:.0f}x their usual): {src['title']!r}")
        short_path = download_short(src["video_id"], work / "short.mp4", log)
        item["short_path"] = str(short_path)

        words = original.fetch_caption_words(src["video_id"], log)
        if not words:
            log("No captions on the Short; transcribing it with Whisper to know what is said.")
            _, segs = maker.transcribe_video_with_whisper(str(short_path), model_name=WHISPER_MODEL,
                                                          initial_prompt=src["title"])
            words = original.words_from_whisper(segs)
        short_text = " ".join(w for w, _ in words)

        log("Looking for the full original video...")
        orig = original.find_original(src, words, short_text, llm if has_gemini() else None, skip_channels, log)
        clip = short_path
        item["mode"] = "refurbish"
        if orig:
            if find_duplicate(orig, item["id"]):
                raise Duplicate(orig["title"])
            start, end = original.cut_bounds(orig)
            log(f"Found it: {orig['title']!r} ({orig['channel']}) at {mmss(start)}-{mmss(end)}, "
                f"{int(orig['ratio'] * 100)}% of the words match. Downloading that part (best quality up to 1080p)...")
            try:
                clip = original.download_section(orig["video_id"], start, end, work / f"clip_v{item['version']}.mp4", log)
                item.update(mode="original", original=orig, clip_start=start, clip_end=end)
            except Exception as e:
                log(f"{e}. Using the Short instead.")
                item["original_unavailable"] = orig
        else:
            log("Original not found; remaking the Short itself (watermarks removed, sharpened).")
        item["clip_path"] = str(clip)
        item["clip_height"] = clip_height(str(clip))

        if item["mode"] == "original":
            item["settings"]["captions"] = True
        else:
            item["settings"]["captions"] = (not has_burned_captions(short_path)) if has_gemini() else False
        log("Adding our captions." if item["settings"]["captions"] else "The Short already shows captions; keeping those.")

        transcript = transcribe(item, log)
        raw_title = src["title"] + (f" | {orig['title']}" if item["mode"] == "original" else "")
        hints = (src.get("description") or "")[:600] + (f" | Original channel: {orig['channel']}" if orig else "")
        speaker = studio.extract_speaker_name(raw_title, transcript, hints, studio.grab_frame_jpeg(short_path))
        item["speaker"] = speaker
        item["hook_title"] = studio.generate_hook_from_transcript(transcript, raw_title, speaker,
                                                                  proven_title=src["title"], proven_views=src["views"])
        log(f"Banner: {item['hook_title']}")

        render(item, log)
        meta = studio.generate_shorts_metadata(raw_title, item["hook_title"], transcript, speaker)
        item["meta"] = {k: meta[k] for k in ("title", "synopsis", "hashtags", "tags")}
        item["status"] = "review"
        log("Ready for review.")
    except Duplicate:
        if item.get("version", 0) == 0:
            store.delete_item(item["id"])
        shutil.rmtree(work, ignore_errors=True)
        raise
    except Exception as e:
        traceback.print_exc()
        item["status"] = "failed"
        item["error"] = str(e).splitlines()[0][:300] if str(e) else type(e).__name__
        log(f"Failed: {item['error']}")
    store.save_item(item)
    return item


# ---------- owner's decisions ----------

REVISION_PROMPT = """You edit YouTube Shorts for Startup Daily. The owner watched this Short and asked for changes.
Turn the request into edits. Fill only what the request asks to change; leave everything else null or 0.

Banner on the video (orange bar, ALL CAPS, 4-8 words): {hook}
YouTube title: {title}
Description text: {synopsis}
Clip length: {length:.0f} seconds. {footage}
Our captions burned in: {captions}. Watermark removal: {watermark}. Our logo badge: {logo}.
What is said, with seconds from the start of the clip:
{timed}

Owner's request: "{request}"

Return ONLY JSON:
{{"banner_title": null, "youtube_title": null, "synopsis": null,
  "remove_from_start": 0, "add_before_start": 0, "remove_from_end": 0, "add_after_end": 0,
  "captions": null, "remove_watermark": null, "logo": null,
  "cannot_do": ""}}
The four timing fields are seconds, always 0 or positive:
- remove_from_start: cut this much off the beginning ("cut the first 2 seconds" -> 2; "start when he says X" -> the time X is said).
- add_before_start: include this much earlier footage ("start 3 seconds earlier" -> 3).
- remove_from_end: cut this much off the end ("drop the last 5 seconds" -> 5; "end after he says Y" -> clip length minus the time Y ends).
- add_after_end: include this much more footage after the end ("let it run 4 more seconds" -> 4).
banner_title in ALL CAPS; youtube_title in Title Case ending with #shorts.
cannot_do: anything requested that these edits cannot do (e.g. different music), else ""."""


def plan_revision(item: dict, request: str) -> dict:
    meta = item.get("meta") or {}
    if item.get("phrases"):
        timed = "\n".join(f"{s:>5.1f}s {text}" for s, text in item["phrases"][:120])
    else:
        timed = "\n".join(f"{s:>5.1f}-{e:<5.1f} {text}" for s, e, text in (item.get("segments") or [])[:80])
    footage = ("Cut from the full original video, so it can start earlier or end later."
               if item.get("mode") == "original" else "It is the Short itself, so it can only be shortened.")
    prompt = REVISION_PROMPT.format(
        hook=item.get("hook_title", ""), title=meta.get("title", ""), synopsis=meta.get("synopsis", ""),
        length=clip_duration(item["clip_path"]), footage=footage, captions=item["settings"].get("captions"),
        watermark=item["settings"].get("remove_watermark"), logo=item["settings"].get("logo"),
        timed=timed or "(no transcript)", request=request)
    raw = llm(prompt).strip().removeprefix("```json").removeprefix("```").removesuffix("```").strip()
    return json.loads(raw)


def revise_item(item_id: str, request: str) -> None:
    item = store.get_item(item_id)
    if not item:
        return
    log = item_logger(item)
    log(f"Change requested: {request}")
    done, notes = [], []
    try:
        plan = plan_revision(item, request)
        rerender = False
        meta = item.setdefault("meta", {})

        if plan.get("banner_title"):
            item["hook_title"] = str(plan["banner_title"]).strip().upper()
            done.append(f"banner is now “{item['hook_title']}”")
            rerender = True
        if plan.get("youtube_title"):
            title = str(plan["youtube_title"]).strip()
            meta["title"] = title if "#shorts" in title.lower() else f"{title} #shorts"
            done.append("new YouTube title")
        if plan.get("synopsis"):
            meta["synopsis"] = str(plan["synopsis"]).strip()
            done.append("new description")
        for key, label in (("captions", "captions"), ("remove_watermark", "watermark removal"), ("logo", "logo badge")):
            if plan.get(key) is not None and bool(plan[key]) != bool(item["settings"].get(key)):
                item["settings"][key] = bool(plan[key])
                done.append(f"{label} {'on' if plan[key] else 'off'}")
                rerender = True

        num = lambda key: abs(float(plan.get(key) or 0))
        start_shift = num("remove_from_start") - num("add_before_start")   # + = start later
        end_shift = num("add_after_end") - num("remove_from_end")          # + = end later
        retranscribe = False
        if abs(start_shift) >= 0.2 or abs(end_shift) >= 0.2:
            item["version"] += 1
            work = WORK_DIR / item["id"]
            if item.get("mode") == "original":
                start = max(0.0, item["clip_start"] + start_shift)
                end = min(item["original"]["duration"], item["clip_end"] + end_shift)
                if not 5 <= end - start <= 180:
                    raise ValueError(f"that would make the clip {end - start:.0f} seconds long")
                log(f"Re-cutting the original at {mmss(start)}-{mmss(end)}...")
                clip = original.download_section(item["original"]["video_id"], start, end, work / f"clip_v{item['version']}.mp4", log)
                item.update(clip_start=start, clip_end=end, clip_path=str(clip), clip_height=clip_height(str(clip)))
            else:
                if start_shift < 0 or end_shift > 0:
                    notes.append("the Short can only be shortened, not made longer")
                length = clip_duration(item["short_path"])
                s, e = max(0.0, start_shift), length + min(0.0, end_shift)
                if e - s < 5:
                    raise ValueError("that would leave less than 5 seconds")
                clip = work / f"clip_v{item['version']}.mp4"
                subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{s:.2f}", "-to", f"{e:.2f}", "-i", item["short_path"],
                                "-c:v", "libx264", "-crf", "14", "-preset", "veryfast", "-c:a", "aac", "-b:a", "192k", str(clip)], check=True)
                item["clip_path"] = str(clip)
            done.append(f"clip now {clip_duration(item['clip_path']):.0f}s")
            retranscribe = rerender = True

        if plan.get("cannot_do"):
            notes.append(str(plan["cannot_do"]))
        if rerender:
            if not retranscribe:
                item["version"] += 1
                old_ass = item.get("ass_path")
                if old_ass and Path(old_ass).exists():
                    new_ass = WORK_DIR / item["id"] / f"captions_v{item['version']}.ass"
                    shutil.copy(old_ass, new_ass)
                    item["ass_path"] = str(new_ass)
            else:
                transcribe(item, log)
            render(item, log)
        note = ("Done: " + "; ".join(done) + "." if done else "I couldn't turn that into an edit.") + \
               (" Not possible: " + "; ".join(notes) + "." if notes else "")
    except Exception as e:
        traceback.print_exc()
        note = f"I couldn't make that change ({e}). The Short is unchanged."
    item["feedback"].append({"kind": "changes", "text": request, "at": store.now_iso(), "result": note})
    item["status"] = "review"
    log(note)
    store.save_item(item)
    hub.push_item(item, log)
    subject, body = mailer.revised(item, note)
    mailer.send(subject, body, log)


def approve_item(item_id: str, edits: dict) -> None:
    item = store.get_item(item_id)
    if not item:
        return
    log = item_logger(item)
    meta = item.setdefault("meta", {})
    for key in ("title", "synopsis"):
        if isinstance(edits.get(key), str) and edits[key].strip():
            meta[key] = edits[key].strip()
    for key in ("hashtags", "tags"):
        if isinstance(edits.get(key), list):
            meta[key] = [str(x).strip() for x in edits[key] if str(x).strip()]
    if "#shorts" not in meta.get("title", "").lower():
        meta["title"] = f"{meta.get('title', '').strip()} #shorts".strip()
    item["feedback"].append({"kind": "approve", "text": "", "at": store.now_iso()})
    item["status"] = "approved"
    log("Approved.")
    push_to_postiz(item)


POSTIZ_RETRY_EVERY = timedelta(minutes=15)
POSTIZ_LOCK = threading.Lock()


def postiz_up() -> tuple[bool, str]:
    """Cheap read-only check before uploading anything."""
    s = get_settings()
    if not s.postiz_api_key_value or not s.postiz_youtube_integration_id:
        return False, "Postiz is not set up in .env"
    try:
        import requests
        r = requests.get(f"{s.postiz_url.rstrip('/')}/api/public/v1/integrations",
                         headers={"Authorization": s.postiz_api_key_value}, timeout=20)
    except Exception as e:
        return False, f"Postiz can't be reached ({type(e).__name__})"
    if r.status_code >= 500:
        return False, f"Postiz is down ({r.status_code})"
    if r.status_code in (401, 403):
        return False, "Postiz refused the API key; it may have been rotated. Update POSTIZ_API_KEY in .env"
    return True, ""


def push_to_postiz(item: dict) -> None:
    """
    Schedules an approved Short in the next free slot. If Postiz is down, the Short stays
    'approved' and the daily clock tries again every 15 minutes; nothing for the owner to redo.
    """
    with POSTIZ_LOCK:
        # Approving and the 15-minute retry can fire together: only one may upload a Short.
        fresh = store.get_item(item["id"])
        if fresh and (fresh["status"] not in ("approved", "scheduling") or fresh.get("postiz_post_id")):
            return
        _push_to_postiz(item)


def _push_to_postiz(item: dict) -> None:
    log = item_logger(item)
    meta = item.get("meta") or {}
    up, why = postiz_up()
    if not up:
        item.update(status="approved", scheduled_at=None, error=f"{why}. It will be scheduled automatically once Postiz answers.")
        log(item["error"])
        store.save_item(item)
        return
    try:
        item.update(status="scheduling", scheduled_at=iso_z(next_free_slot()), error=None)
        store.save_item(item)
        log(f"Uploading to Postiz for {human_time(item['scheduled_at'])}...")
        res = studio.schedule_postiz_short(
            output_filename=item["output_filename"], title=meta["title"],
            description=studio.build_description_html(meta.get("synopsis", ""), meta.get("hashtags", [])),
            tags=meta.get("tags", []), scheduled_date_utc=item["scheduled_at"], post_type="schedule")
        item.update(status="scheduled", postiz_post_id=res["post_id"], postiz_preview_url=res["preview_url"],
                    scheduled_human=human_time(item["scheduled_at"]), error=None)
        store.mark_source(item["source_id"], "used", "posted")
        log(f"Scheduled on Postiz for {item['scheduled_human']}.")
        shutil.rmtree(WORK_DIR / item["id"], ignore_errors=True)
    except Exception as e:
        traceback.print_exc()
        reason = str(getattr(e, "detail", None) or e)
        reason = re.sub(r"<[^>]+>", " ", reason)          # Postiz error pages are HTML
        reason = " ".join(reason.split())[:200]
        item.update(status="approved", scheduled_at=None,
                    error=f"Postiz didn't take it yet ({reason}). It retries automatically every 15 minutes.")
        log(item["error"])
    store.save_item(item)


def retry_approved() -> None:
    for item in store.list_items(["approved"], limit=100):
        push_to_postiz(item)


def remake_item(item_id: str) -> None:
    item = store.get_item(item_id)
    src = store.get_source(item["source_id"]) if item else None
    if not src:
        return
    repost_handles = {c["handle"].lower() for c in research.watched_channels() if c.get("reposts", True)}
    skip = {c["channel_id"] for c in store.list_channels() if (c["handle"] or "").lower() in repost_handles}
    try:
        hub.push_item(make_item(src, skip, item))
    except Duplicate as d:
        item = store.get_item(item_id)
        item.update(status="failed", error=f"Same moment as a Short we already made ({d}).")
        store.save_item(item)


def reject_item(item_id: str, reason: str) -> dict:
    item = store.get_item(item_id)
    item["feedback"].append({"kind": "reject", "text": reason.strip(), "at": store.now_iso()})
    item["status"] = "rejected"
    store.mark_source(item["source_id"], "skipped", f"rejected: {reason}")
    shutil.rmtree(WORK_DIR / item["id"], ignore_errors=True)
    item_logger(item)(f"Rejected{': ' + reason.strip() if reason.strip() else ''}.")
    return item


def in_background(fn: Callable, *args) -> None:
    threading.Thread(target=fn, args=args, daemon=True).start()


# ---------- the daily run ----------

def run_state() -> dict:
    return store.kv_get("run", {"running": False})


def maybe_update_ytdlp(log: Callable[[str], None]) -> None:
    """YouTube changes often and yt-dlp follows; update it once a week."""
    last = store.kv_get("ytdlp_updated")
    if last and datetime.now(timezone.utc) - datetime.fromisoformat(last) < YTDLP_UPDATE_EVERY:
        return
    res = subprocess.run([sys.executable, "-m", "pip", "install", "-U", "--quiet", "yt-dlp"],
                         capture_output=True, text=True, timeout=600)
    log("yt-dlp updated." if res.returncode == 0 else f"yt-dlp update failed: {res.stderr.strip()[-200:]}")
    if res.returncode == 0:
        store.kv_set("ytdlp_updated", datetime.now(timezone.utc).isoformat())


def cleanup_old_work(log: Callable[[str], None]) -> None:
    cutoff_work = datetime.now(timezone.utc) - timedelta(days=2)
    cutoff_video = datetime.now(timezone.utc) - timedelta(days=14)
    for item in store.list_items(["scheduled", "rejected", "failed"], limit=1000):
        updated = datetime.strptime(item["updated_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        if updated < cutoff_work:
            shutil.rmtree(WORK_DIR / item["id"], ignore_errors=True)
        if item["status"] != "scheduled" and updated < cutoff_video and item.get("output_filename"):
            (studio.OUTPUT_DIR / item["output_filename"]).unlink(missing_ok=True)
            if item.get("check_image"):
                (studio.OUTPUT_DIR / item["check_image"]).unlink(missing_ok=True)


def is_network_error(e: BaseException) -> bool:
    return isinstance(e, (requests.ConnectionError, requests.Timeout))


def wait_for_internet(log: Callable[[str], None], max_wait: float = NET_WAIT_SECONDS) -> None:
    """The run often starts the moment the laptop wakes, before Wi-Fi is back: wait for it."""
    deadline = time.monotonic() + max_wait
    said = False
    while True:
        try:
            requests.head("https://www.googleapis.com/", timeout=10)
            if said:
                log("Internet is back.")
            return
        except requests.RequestException:
            if time.monotonic() >= deadline:
                raise requests.ConnectionError(f"No internet for {int(max_wait // 60)} minutes.")
            if not said:
                log("No internet yet (the laptop probably just woke up); waiting for it.")
                said = True
            time.sleep(30)


def pending_retry() -> Optional[dict]:
    retry = store.kv_get("run_retry")
    return retry if retry and retry.get("day") == local_today() and retry.get("at") else None


def run_daily(trigger: str = "schedule", count: Optional[int] = None) -> bool:
    if not RUN_LOCK.acquire(blocking=False):
        return False
    started = store.now_iso()
    lines: list[str] = []

    def log(msg: str) -> None:
        lines.append(f"[{time.strftime('%H:%M:%S')}] {msg}")
        print(f"[autopilot] {msg}")
        store.kv_set("run", {"running": True, "trigger": trigger, "started_at": started, "log": lines[-120:]})

    made: list[dict] = []
    failed: list[dict] = []
    try:
        settings = get_settings()
        per_day = count or settings.autopilot_per_day
        store.kv_set("last_run_day", local_today())
        log(f"Run started ({trigger}).")
        wait_for_internet(log)
        maybe_update_ytdlp(log)
        research.refresh_sources(log)
        repost_handles = {c["handle"].lower() for c in research.watched_channels() if c.get("reposts", True)}
        skip_channels = {c["channel_id"] for c in store.list_channels() if (c["handle"] or "").lower() in repost_handles}
        picks = research.pick_candidates(per_day + 3, llm if has_gemini() else None, log=log)
        log(f"{len(picks)} proven Shorts to try: " + "; ".join(f"{p['title'][:50]!r}" for p in picks))
        for src in picks:
            if len(made) >= per_day:
                break
            store.mark_source(src["video_id"], "used", f"picked {local_today()}")
            try:
                item = make_item(src, skip_channels)
            except Duplicate as d:
                log(f"Skipped {src['title'][:50]!r}: same moment as a Short we already made ({d}).")
                continue
            (made if item["status"] == "review" else failed).append(item)
            hub.push_item(item, log)
            if item["status"] == "failed":
                store.mark_source(src["video_id"], "skipped", item.get("error", ""))
            log(f"{'Ready' if item['status'] == 'review' else 'Failed'}: {item.get('hook_title') or src['title'][:60]}")

        results, previous = [], store.kv_get("results_snapshot", {})
        try:
            results = research.own_channel_results()
        except Exception as e:
            log(f"Could not read the channel's results: {e}")
        notes = [] if picks else ["No unused proven Shorts left on the watched channels. Add channels in config/channels.json."]
        made_ids = {i["id"] for i in made}
        waiting = [i for i in store.list_items(["review"], limit=50) if i["id"] not in made_ids]
        subject, body = mailer.digest(made, failed, results, previous, notes, waiting)
        log("Review email sent." if mailer.send(subject, body, log) else "Review email NOT sent.")
        if results:
            store.kv_set("results_snapshot", {v["video_id"]: v["views"] for v in results})
        cleanup_old_work(log)
        store.kv_set("run_retry", None)
        log(f"Done: {len(made)} ready for review, {len(failed)} failed.")
        return True
    except Exception as e:
        traceback.print_exc()
        log(f"Run failed: {e}")
        before = store.kv_get("run_retry") or {}
        tries = (before.get("tries", 0) if before.get("day") == local_today() else 0) + 1
        if is_network_error(e) and not made and tries < NET_TRIES:
            # The internet dropped: no email, just try again a bit later.
            at = datetime.now(timezone.utc) + NET_RETRY_GAP
            store.kv_set("run_retry", {"day": local_today(), "tries": tries, "at": at.isoformat()})
            log(f"The internet dropped; trying again at {at.astimezone(local_tz()):%H:%M} "
                f"(try {tries + 1} of {NET_TRIES}).")
            return True
        store.kv_set("run_retry", None)
        if is_network_error(e):
            e = RuntimeError(f"No working internet after {tries} tries ({e}). "
                             "It runs again tomorrow, or press Run now on the review page.")
        mailer.send("Startup Daily autopilot: today's run failed",
                    f"<p>The run stopped with this error:</p><pre>{str(e)[:800]}</pre>"
                    f"<p>{len(made)} Short(s) were made before it stopped.</p>", log)
        return True
    finally:
        state = {"running": False, "trigger": trigger, "started_at": started,
                 "finished_at": store.now_iso(), "made": len(made), "failed": len(failed), "log": lines[-120:]}
        store.kv_set("run", state)
        RUN_LOCK.release()
        hub.push_run_state(state)


def next_run_at() -> Optional[str]:
    settings = get_settings()
    if not settings.autopilot_enabled or store.kv_get("paused", False):
        return None
    retry = pending_retry()
    if retry:
        return iso_z(datetime.fromisoformat(retry["at"]))
    hh, mm = (int(x) for x in settings.autopilot_run_at.split(":"))
    now = datetime.now(local_tz())
    run = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
    if store.kv_get("last_run_day") == local_today():
        run += timedelta(days=1)
    elif now > run:
        run = now  # missed today's time (laptop was off): runs within a minute
    return iso_z(run)


_last_postiz_retry = [datetime.min.replace(tzinfo=timezone.utc)]
_last_hub_sync = [datetime.min.replace(tzinfo=timezone.utc)]


def _start_revision(item_id: str, request: str) -> None:
    in_background(revise_item, item_id, request)


def _start_requested_run() -> None:
    if not RUN_LOCK.locked():
        in_background(run_daily, "manual")


def _tick() -> None:
    # The laptop picks up decisions, change requests and "Run now" from the online review page.
    if hub.is_maker() and hub.due(_last_hub_sync):
        in_background(hub.sync, _start_revision, _start_requested_run)
    # Approved Shorts that Postiz couldn't take yet: try again every 15 minutes (even when paused).
    if datetime.now(timezone.utc) - _last_postiz_retry[0] >= POSTIZ_RETRY_EVERY:
        _last_postiz_retry[0] = datetime.now(timezone.utc)
        if store.list_items(["approved"], limit=1):
            in_background(retry_approved)
    settings = get_settings()
    if not settings.autopilot_enabled or store.kv_get("paused", False) or RUN_LOCK.locked():
        return
    retry = pending_retry()
    if retry and datetime.now(timezone.utc) >= datetime.fromisoformat(retry["at"]):
        in_background(run_daily, "retry")
        return
    hh, mm = (int(x) for x in settings.autopilot_run_at.split(":"))
    now = datetime.now(local_tz())
    # Runs at the set time, or as soon as the laptop is on after it (catch-up), once a day.
    if (now.hour, now.minute) >= (hh, mm) and store.kv_get("last_run_day") != local_today():
        in_background(run_daily, "schedule")


def recover_interrupted() -> None:
    """After a restart nothing is still working: put half-done items back where the owner can act."""
    state = run_state()
    if state.get("running"):
        store.kv_set("run", {**state, "running": False, "finished_at": store.now_iso()})
    for item in store.list_items(["making", "revising", "scheduling"], limit=1000):
        if item["status"] == "making":
            item.update(status="failed", error="Interrupted (the studio was closed while making it).")
        elif item["status"] == "scheduling":
            item.update(status="approved", scheduled_at=None, error="Interrupted by a restart; it retries automatically.")
        elif hub.is_maker():
            item.update(status="review", change_taken=None, error=None)   # the hub still has the request
        else:
            item.update(status="review", error="Interrupted by a restart; ask for the change again.")
        store.save_item(item)


def start_loop() -> None:
    recover_interrupted()

    def loop() -> None:
        time.sleep(20)
        while True:
            try:
                _tick()
            except Exception:
                traceback.print_exc()
            time.sleep(60)
    threading.Thread(target=loop, daemon=True, name="autopilot-loop").start()
