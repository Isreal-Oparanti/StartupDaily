"""
Startup Daily - Automated Video Pipeline
Takes raw video clips (URL or local file), crops watermarks, fits into the 
Startup Daily branded 9:16 template, dynamically prints episode title on the orange bar,
generates styled captions, and optionally schedules via Postiz.
"""

import io
import os
import shutil
import sys
import argparse
import subprocess
import tempfile
import json
from pathlib import Path
from typing import Optional, Tuple, List
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont
import numpy as np

ASSETS_DIR = Path(__file__).parent / "assets"
TEMPLATE_PATH = ASSETS_DIR / "template.png"
LOGO_MARK_PATH = ASSETS_DIR / "logo_mark.png"  # built by make_logo_assets.py
OUTPUT_DIR = Path(__file__).parent / "output"
OUTPUT_DIR.mkdir(exist_ok=True)

# YouTube is phasing out extraction without a JavaScript runtime; use Node when it is installed.
YTDLP = ["yt-dlp", "--no-warnings"] + (["--js-runtimes", "node"] if shutil.which("node") else [])

# 1080x1920 HD Shorts Geometry
CANVAS_WIDTH = 1080
CANVAS_HEIGHT = 1920

# Video Window (where the clip is visible between header and footer)
WINDOW_TOP = 295
WINDOW_BOTTOM = 1460
WINDOW_HEIGHT = WINDOW_BOTTOM - WINDOW_TOP  # 1165px

# Orange Title Bar Geometry (in 1080x1920)
TITLE_BAR_TOP = 1461
TITLE_BAR_BOTTOM = 1609
TITLE_BAR_HEIGHT = TITLE_BAR_BOTTOM - TITLE_BAR_TOP  # 148px
TITLE_BAR_LEFT = 80
TITLE_BAR_RIGHT = 860

# Quality pass on the footage: a light denoise takes out compression blocks so they aren't
# enlarged, Lanczos scales more sharply than the default, and contrast-adaptive sharpening
# restores edges without halos. Measured on a 720p source: visibly crisper, ~1.7x encode time.
# The temporal part is kept low: at 6 it smeared motion on soft reposts (owner: "smudged").
ENHANCE_BEFORE_SCALE = "hqdn3d=1.2:1.2:2:2"
ENHANCE_AFTER_SCALE = "cas=0.6"


def get_font(size: int):
    """Finds a bold, punchy font available on the system."""
    font_candidates = [
        r"C:\Windows\Fonts\ariblk.ttf",   # Arial Black
        r"C:\Windows\Fonts\impact.ttf",   # Impact
        r"C:\Windows\Fonts\arialbd.ttf",  # Arial Bold
        r"C:\Windows\Fonts\segoeuib.ttf", # Segoe UI Bold
        # The same fonts on a Linux server (Ubuntu package ttf-mscorefonts-installer).
        "/usr/share/fonts/truetype/msttcorefonts/Arial_Black.ttf",
        "/usr/share/fonts/truetype/msttcorefonts/Impact.ttf",
        "/usr/share/fonts/truetype/msttcorefonts/Arial_Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    ]
    for p in font_candidates:
        if os.path.exists(p):
            try:
                return ImageFont.truetype(p, size)
            except Exception:
                continue
    return ImageFont.load_default()


def fit_title_lines(title: str, max_w: float, max_h: float):
    """Largest font that fits the title on one line, else on two balanced lines.

    Long titles are shrunk and wrapped instead of running off the orange bar.
    """
    def height(font, n):
        line_h = font.getbbox("HG")[3]
        return line_h * n + int(line_h * 0.18) * (n - 1)

    for size in range(44, 29, -2):
        font = get_font(size)
        if font.getlength(title) <= max_w and height(font, 1) <= max_h:
            return [title], font

    words = title.split()
    if len(words) > 1:
        # Split where the two lines are closest in width
        font = get_font(40)
        split = min(range(1, len(words)), key=lambda i: abs(
            font.getlength(" ".join(words[:i])) - font.getlength(" ".join(words[i:]))))
        lines = [" ".join(words[:split]), " ".join(words[split:])]
        for size in range(40, 17, -2):
            font = get_font(size)
            if max(font.getlength(l) for l in lines) <= max_w and height(font, 2) <= max_h:
                return lines, font

    return [title], get_font(18)


def generate_branded_overlay(title: str, output_path: str):
    """
    Builds the 1080x1920 overlay image:
    - Top header: branding, @startupsdaily, Subscribe button
    - Center window (y: 295 to 1460): TRANSPARENT so video shows through
    - Bottom: Orange bar with dynamic title, and tech circuit graphics
    """
    if not TEMPLATE_PATH.exists():
        raise FileNotFoundError(f"Template not found at {TEMPLATE_PATH}")

    # Load template and resize to 1080x1920
    base = Image.open(TEMPLATE_PATH).convert("RGBA")
    overlay = base.resize((CANVAS_WIDTH, CANVAS_HEIGHT), Image.Resampling.LANCZOS)
    arr = np.array(overlay)

    # Cut out transparent window for the video
    arr[WINDOW_TOP:WINDOW_BOTTOM, :, 3] = 0
    overlay = Image.fromarray(arr)

    # Draw the dynamic title on the orange bar
    if title:
        draw = ImageDraw.Draw(overlay)
        title_clean = title.strip().upper()

        target_w = TITLE_BAR_RIGHT - TITLE_BAR_LEFT
        lines, font = fit_title_lines(title_clean, target_w * 0.88, TITLE_BAR_HEIGHT * 0.78)

        # Center the block of lines horizontally and vertically within the orange banner
        line_h = font.getbbox("HG")[3]
        gap = int(line_h * 0.18)
        block_h = line_h * len(lines) + gap * (len(lines) - 1)
        y = TITLE_BAR_TOP + (TITLE_BAR_HEIGHT - block_h) / 2
        for line in lines:
            w = font.getlength(line)
            draw.text((TITLE_BAR_LEFT + (target_w - w) / 2, y), line, fill="white", font=font)
            y += line_h + gap

    overlay.save(output_path, format="PNG")
    return output_path


def get_candidate_urls(raw_url: str):
    """Generates candidate URLs, stripping tracking params and correcting Telegram font typos (e.g. II -> ll)."""
    raw_url = raw_url.strip()
    base = raw_url.split("?")[0].strip()

    # YouTube video URLs should prioritize the clean URL without tracking params
    candidates = [base]

    # Common Telegram font typo: II (capital i) instead of ll (lowercase L)
    if "II" in base:
        fixed = base.replace("II", "ll")
        if fixed not in candidates:
            candidates.insert(0, fixed)  # Try corrected URL first

    if "I" in base and "II" not in base:
        fixed = base.replace("I", "l")
        if fixed not in candidates:
            candidates.append(fixed)

    # Include original raw_url with query params as fallback if different
    if raw_url != base and raw_url not in candidates:
        candidates.append(raw_url)

    return candidates


def download_source_video(url: str, output_path: str):
    """Downloads source video using yt-dlp with smart URL retry for common visual typos."""
    print(f"[*] Downloading source video from: {url}")

    urls_to_try = get_candidate_urls(url)
    last_error = ""

    for try_url in urls_to_try:
        cmd = YTDLP + [
            "--format", "bv*[ext=mp4]+ba[ext=m4a]/b[ext=mp4]/best",
            "--merge-output-format", "mp4",
            "--output", output_path,
            "--force-overwrites",
            "--no-playlist",
            "--retries", "3",
            try_url
        ]
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode == 0:
            print(f"[+] Downloaded successfully using: {try_url}")
            return output_path
        else:
            last_error = res.stderr or res.stdout

    # If all tries failed, extract the clean error line
    error_lines = [line.strip() for line in last_error.splitlines() if "ERROR:" in line]
    clean_msg = " | ".join(error_lines) if error_lines else last_error.strip()
    raise RuntimeError(f"Download failed: {clean_msg}")


def chunk_words(segments: list, words_per_chunk: int = 4, max_chars: int = 28) -> list:
    """
    Chunks Whisper segments or word timestamps into snappy, organized 3-5 word subtitle lines.
    Matches Startup Bell formatting: short, punchy phrases that stay synchronized with speech.
    """
    all_words = []
    for seg in segments:
        for w in seg.get("words", []):
            word_txt = w.get("word", "").strip()
            if word_txt:
                all_words.append({
                    "word": word_txt,
                    "start": float(w["start"]),
                    "end": float(w["end"])
                })

    # Robust fallback if Whisper word timestamps were not extracted
    if not all_words:
        for seg in segments:
            text = seg.get("text", "").strip()
            if not text:
                continue
            seg_start = float(seg["start"])
            seg_end = float(seg["end"])
            words = text.split()
            if not words:
                continue
            word_dur = max(0.15, (seg_end - seg_start) / len(words))
            for i, w in enumerate(words):
                w_start = seg_start + i * word_dur
                w_end = min(seg_end, w_start + word_dur)
                all_words.append({"word": w, "start": w_start, "end": w_end})

    chunks = []
    curr = []
    for w in all_words:
        curr.append(w)
        chars = sum(len(x["word"]) for x in curr) + len(curr) - 1
        has_punct = curr[-1]["word"][-1] in {".", ",", "!", "?", ";"}
        if len(curr) >= words_per_chunk or chars >= max_chars or (has_punct and len(curr) >= 2):
            chunks.append((curr[0]["start"], curr[-1]["end"], " ".join(x["word"] for x in curr)))
            curr = []
    if curr:
        chunks.append((curr[0]["start"], curr[-1]["end"], " ".join(x["word"] for x in curr)))
    return chunks


def update_ass_margin_v(ass_path: str, new_margin_v: int):
    """Updates MarginV in the ASS subtitle file to place captions accurately relative to the video footage."""
    if not ass_path or not os.path.exists(ass_path):
        return
    try:
        with open(ass_path, "r", encoding="utf-8") as f:
            lines = f.readlines()
        new_lines = []
        for line in lines:
            if line.startswith("Style: StartupCaption,"):
                parts = line.strip().split(",")
                if len(parts) >= 22:
                    parts[21] = str(new_margin_v)
                    line = ",".join(parts) + "\n"
            new_lines.append(line)
        with open(ass_path, "w", encoding="utf-8") as f:
            f.writelines(new_lines)
        print(f"[*] Subtitle placement tuned: MarginV = {new_margin_v}")
    except Exception as e:
        print(f"[!] Could not update ASS MarginV: {e}")


def transcribe_video_with_whisper(video_path: str, ass_path: Optional[str] = None, margin_v: int = 785,
                                  model_name: str = "base", initial_prompt: Optional[str] = None) -> tuple[str, list]:
    """
    Transcribes audio using Whisper AI with word-level timestamps.
    Returns (full_transcript_text, segments).
    If ass_path is provided, writes styled ASS subtitle file in Startup Bell format:
    - Snappy 3-5 word chunks
    - Crisp Arial font in clean semi-transparent rounded pill box
    - Perfectly placed inside the video footage near the bottom edge
    """
    print("[*] Transcribing audio with Whisper AI (word-level sync)...")
    import whisper

    # "base" is quick for the by-hand page; the autopilot uses "small.en", slower but it gets names
    # and brands right. initial_prompt (e.g. the video titles) nudges the spelling of those names.
    model = whisper.load_model(model_name)
    result = model.transcribe(video_path, word_timestamps=True, fp16=False, initial_prompt=initial_prompt)

    segments = result.get("segments", [])
    full_text = " ".join([seg["text"].strip() for seg in segments if seg.get("text")]).strip()

    if ass_path:
        # BorderStyle=3: translucent pill box behind text
        # Outline=8: box padding around text
        # BackColour=&H40000000: ~75% dark translucent black pill
        # PrimaryColour=&H00FFFFFF: solid clean white
        # Alignment=2 with MarginV=785: centered inside bottom of 16:9 video footage
        ass_header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {CANVAS_WIDTH}
PlayResY: {CANVAS_HEIGHT}

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: StartupCaption,Arial,38,&H00FFFFFF,&H000000FF,&H00000000,&H40000000,1,0,0,0,100,100,0,0,3,8,0,2,80,80,{margin_v},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
        def format_time(t_secs):
            hours = int(t_secs // 3600)
            mins = int((t_secs % 3600) // 60)
            secs = int(t_secs % 60)
            cs = int(round((t_secs - int(t_secs)) * 100))
            if cs >= 100:
                cs = 99
            return f"{hours:01d}:{mins:02d}:{secs:02d}.{cs:02d}"

        chunks = chunk_words(segments)
        events = []
        for start_t, end_t, text in chunks:
            if text.strip():
                start_str = format_time(start_t)
                end_str = format_time(end_t)
                events.append(f"Dialogue: 0,{start_str},{end_str},StartupCaption,,0,0,0,,{text.strip()}")

        with open(ass_path, "w", encoding="utf-8") as f:
            f.write(ass_header + "\n".join(events) + "\n")
        print(f"[*] Subtitle ASS file generated ({len(events)} punchy lines in Startup Bell style)")

    return full_text, segments


def generate_subtitles_whisper(video_path: str, ass_path: str):
    """Backwards compatible subtitle generator."""
    transcribe_video_with_whisper(video_path, ass_path)


def detect_moving_block(gray_frames: list) -> Optional[Tuple[int, int]]:
    """
    Rows of real footage change between frames; a still backdrop and added titles don't.
    Returns (top, bottom) of the largest moving block, snapped outward to the footage's
    rectangle edge when one is visible, or None if the movement fills the frame.
    """
    if len(gray_frames) < 4:
        return None
    stack = np.stack(gray_frames)
    h = stack.shape[1]
    row_motion = stack.std(axis=0).mean(axis=1)
    row_motion = np.convolve(row_motion, np.ones(9) / 9, mode="same")
    backdrop = float(np.median(row_motion))
    moving = row_motion > max(2 * backdrop, backdrop + 1.5)

    # Largest contiguous run of moving rows, bridging gaps of up to 2% of the height
    runs, start, gap = [], None, 0
    for y in range(h):
        if moving[y]:
            start = y if start is None else start
            gap = 0
        elif start is not None:
            gap += 1
            if gap > h * 0.02:
                runs.append((start, y - gap))
                start, gap = None, 0
    if start is not None:
        runs.append((start, h - 1 - gap))
    if not runs:
        return None
    top, bot = max(runs, key=lambda r: r[1] - r[0])
    if bot - top < h * 0.2 or bot - top > h * 0.85:
        return None

    # A footage rectangle has a sharp horizontal edge across nearly the full width in
    # every frame. Snap to the strongest one within 25% of the height outside the block.
    edge = (np.abs(np.diff(stack, axis=1)) > 12).mean(axis=2).min(axis=0)
    reach = int(h * 0.25)
    above = edge[max(0, top - reach):top + 1]
    if above.size and above.max() > 0.6:
        top = max(0, top - reach) + int(above.argmax()) + 1
    below = edge[bot:min(h - 1, bot + reach)]
    if below.size and below.max() > 0.6:
        bot = bot + int(below.argmax())
    print(f"[*] Footage found on a still backdrop: rows {top}-{bot} of {h}")
    return top, bot


def detect_video_bounds(video_path: str):
    """
    Analyzes sample frames across the video to detect the exact video boundaries.
    Detects letterbox black margins and isolates the genuine continuous video scene,
    cleanly excluding top third-party titles/captions and bottom watermarks.
    Returns (top_y, bottom_y, total_height) or None if native full-height vertical video.
    """
    try:
        cmd = ['ffprobe', '-v', 'error', '-show_entries', 'format=duration:stream=width,height', '-of', 'default=noprint_wrappers=1', str(video_path)]
        out = subprocess.check_output(cmd, text=True)
        lines = [l for l in out.strip().splitlines() if '=' in l]
        w = int([l.split('=')[1] for l in lines if l.startswith('width=')][0])
        h = int([l.split('=')[1] for l in lines if l.startswith('height=')][0])
        dur = float([l.split('=')[1] for l in lines if l.startswith('duration=')][0])

        with tempfile.TemporaryDirectory() as td:
            # Sample 10 frames across the clip: the luminance envelope finds black bars,
            # the frame-to-frame changes find footage inside a still (non-black) backdrop.
            timestamps = [dur * f for f in np.linspace(0.08, 0.92, 10)]
            max_row_mean = np.zeros(h)
            max_row_peak = np.zeros(h)
            gray_frames = []

            for i, ts in enumerate(timestamps):
                f_path = os.path.join(td, f"frame_{i}.png")
                subprocess.run(['ffmpeg', '-ss', str(ts), '-i', str(video_path), '-vframes', '1', f_path, '-y'], capture_output=True)
                if os.path.exists(f_path):
                    arr = np.array(Image.open(f_path).convert('RGB'), dtype=float)
                    row_means = arr.mean(axis=(1, 2))
                    row_peaks = arr.max(axis=(1, 2))
                    max_row_mean = np.maximum(max_row_mean, row_means)
                    max_row_peak = np.maximum(max_row_peak, row_peaks)
                    gray_frames.append(arr.mean(axis=2))

            # An active video row has real luminance (mean > 3.0 and peak > 25)
            # Black letterbox rows have mean < 1.0 and peak < 10
            row_active = (max_row_mean > 3.0) & (max_row_peak > 25)

            # Group consecutive active rows into contiguous blocks
            blocks = []
            in_block = False
            start = 0
            for y in range(h):
                if row_active[y]:
                    if not in_block:
                        in_block = True
                        start = y
                else:
                    if in_block:
                        in_block = False
                        blocks.append((start, y - 1, y - start))
            if in_block:
                blocks.append((start, h - 1, h - start))

            if not blocks:
                return None

            # The genuine video content is the largest contiguous block of rows
            largest_block = max(blocks, key=lambda b: b[2])
            v_top, v_bot, v_span = largest_block

            # If the largest block covers > 80% of the entire frame, it's a native vertical video
            if v_span > h * 0.80:
                # No black bars. The clip may still be footage on a still backdrop with
                # added titles (e.g. a reposted Short): find the moving block instead.
                # Only for vertical clips: that is where reposts add titles around the footage,
                # and a landscape shot with a still upper wall must not be cropped.
                moving = detect_moving_block(gray_frames) if h > w else None
                if not moving:
                    print("[*] Detected native full-height vertical video; preserving full canvas.")
                    return None
                v_top, v_bot = moving

            # 1px inward safety inset to eliminate edge aliasing
            crop_top = v_top + 1
            crop_bot = v_bot - 1
            print(f"[*] Detected exact genuine video bounds: y={crop_top} to y={crop_bot} (height={crop_bot - crop_top}, width={w})")
            return crop_top, crop_bot, h, w
    except Exception as e:
        print(f"[!] Exact video boundary detection skipped ({e})")

    return None


def build_watermark_mask(video_path: str, boxes: List[Tuple[int, int, int, int]], out_png: str,
                         require_edges: bool = False) -> Optional[str]:
    """
    Turns rough watermark boxes (x0, y0, x1, y1 in source pixels) into an exact mask for ffmpeg's
    removelogo: inside each box, the pixels that keep a sharp edge in nearly every frame are the
    watermark's outline (the footage under it moves). The outline is thickened and its holes are
    filled, so a solid logo (a circle badge) is covered whole and text gets its letters covered.
    Filling only that shape is far less visible than blurring the whole box. A faint or moving
    watermark leaves almost no such pixels, so its whole box is filled instead.
    Returns out_png, or None if there is nothing to mask.
    """
    if not boxes:
        return None
    out = subprocess.check_output(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration:stream=width,height", "-of",
         "default=noprint_wrappers=1", str(video_path)], text=True)
    info = dict(l.split("=", 1) for l in out.strip().splitlines() if "=" in l)
    w, h, dur = int(info["width"]), int(info["height"]), float(info["duration"])

    frames = []
    with tempfile.TemporaryDirectory() as td:
        for i, ts in enumerate(np.linspace(dur * 0.05, dur * 0.95, 12)):
            f_path = os.path.join(td, f"wm_{i}.png")
            subprocess.run(["ffmpeg", "-ss", str(ts), "-i", str(video_path), "-vframes", "1", f_path, "-y"], capture_output=True)
            if os.path.exists(f_path):
                frames.append(np.array(Image.open(f_path).convert("RGB")))
    if len(frames) < 4:
        return None
    stack = np.stack(frames)  # uint8; each box is converted on its own to keep memory low

    mask = np.zeros((h, w), dtype=bool)
    for bx0, by0, bx1, by1 in boxes:
        # Gemini's box can be off by a few dozen pixels: search a wider area, but only keep edges
        # that touch the box itself, so the wall or set behind is not swept in.
        pad = max(16, int(0.4 * max(bx1 - bx0, by1 - by0)))
        x0, y0, x1, y1 = max(0, bx0 - pad), max(0, by0 - pad), min(w, bx1 + pad), min(h, by1 + pad)
        if x1 <= x0 or y1 <= y0:
            continue
        # Colour edges over a 2-pixel step: catches soft (upscaled) logo edges, and a green logo on
        # a grey wall of equal brightness still differs in the red and blue channels.
        region = stack[:, y0:y1, x0:x1, :].astype(np.float32)
        grad = np.zeros(region.shape[:3], dtype=np.float32)
        grad[:, :, 2:] = np.abs(region[:, :, 2:] - region[:, :, :-2]).max(axis=3)
        grad[:, 2:, :] = np.maximum(grad[:, 2:, :], np.abs(region[:, 2:] - region[:, :-2]).max(axis=3))
        outline = (grad > 22).mean(axis=0) > 0.8
        core = (max(0, bx0 - x0), max(0, by0 - y0), min(x1, bx1) - x0, min(y1, by1) - y0)
        if outline[core[1]:core[3], core[0]:core[2]].sum() < 40:
            if require_edges:
                print(f"[*] Nothing fixed at ({bx0},{by0})-({bx1},{by1}); leaving it")
                continue
            mask[by0:by1, bx0:bx1] = True
            print(f"[*] Watermark at ({bx0},{by0})-({bx1},{by1}) is faint or moving: filling its whole box")
            continue
        shape = _solid_shape(outline, core)
        mask[y0:y1, x0:x1] |= shape
        print(f"[*] Watermark at ({bx0},{by0})-({bx1},{by1}): filling {int(shape.sum())} pixels of its shape")

    # removelogo needs real pixels on every side of the fill; at the frame edge it has none
    # and smears colour, so keep the fill a few pixels inside the frame.
    edge = 4
    mask[:edge, :] = mask[-edge:, :] = False
    mask[:, :edge] = mask[:, -edge:] = False
    if not mask.any():
        return None
    Image.fromarray((mask * 255).astype(np.uint8)).save(out_png)
    return out_png


def _solid_shape(outline: np.ndarray, core: Tuple[int, int, int, int]) -> np.ndarray:
    """
    The watermark's solid shape from its persistent edges: thicken them over anti-aliasing, keep
    only the pieces touching the core box, fill what they enclose. When the outline doesn't close
    (part of a soft edge was missed), fill its convex hull instead, which is the whole badge.
    """
    img = Image.fromarray((outline * 255).astype(np.uint8))
    img = img.filter(ImageFilter.MaxFilter(5)).filter(ImageFilter.MaxFilter(5))

    # Keep connected pieces that touch the core box (flood each from a seed inside the box).
    arr = np.array(img)
    cx0, cy0, cx1, cy1 = core
    for y, x in np.argwhere(arr[cy0:cy1, cx0:cx1] == 255):
        if img.getpixel((int(x + cx0), int(y + cy0))) == 255:
            ImageDraw.floodfill(img, (int(x + cx0), int(y + cy0)), 128)
    img = img.point(lambda v: 255 if v == 128 else 0)

    # Fill holes: flood the outside from a 1px border; whatever stays black is enclosed
    padded = Image.new("L", (img.width + 2, img.height + 2), 0)
    padded.paste(img, (1, 1))
    ImageDraw.floodfill(padded, (0, 0), 128)
    holes = padded.point(lambda v: 255 if v == 0 else 0).crop((1, 1, img.width + 1, img.height + 1))
    solid = np.array(ImageChops.lighter(img, holes).filter(ImageFilter.MinFilter(3))) > 0

    hull = _convex_hull_mask(np.array(img) > 0)
    shape = hull if hull.sum() and solid.sum() < 0.6 * hull.sum() else solid

    # Round badges (channel avatars) are the most common watermark: when the shape's box is square
    # and the shape fills most of the circle inside it, fill that whole circle, so an arc whose
    # edge was missed doesn't leave a sliver of the badge behind.
    ys, xs = np.nonzero(shape)
    if len(xs):
        bx0, bx1, by0, by1 = xs.min(), xs.max(), ys.min(), ys.max()
        bw, bh = bx1 - bx0 + 1, by1 - by0 + 1
        if 0.8 <= bw / bh <= 1.25 and shape.sum() >= 0.7 * np.pi / 4 * bw * bh:
            circle = Image.new("L", (shape.shape[1], shape.shape[0]), 0)
            ImageDraw.Draw(circle).ellipse((bx0 - 2, by0 - 2, bx1 + 2, by1 + 2), fill=255)
            shape = shape | (np.array(circle) > 0)
    # Extra all round covers the soft anti-aliased rim and glow (2px left a faint ring of a
    # see-through badge behind).
    grown = Image.fromarray((shape * 255).astype(np.uint8)).filter(ImageFilter.MaxFilter(9))
    return np.array(grown) > 0


def _convex_hull_mask(pixels: np.ndarray) -> np.ndarray:
    """Filled convex hull of the True pixels (monotone chain over each row's ends)."""
    pts = []
    for y in np.unique(np.nonzero(pixels)[0]):
        xs = np.nonzero(pixels[y])[0]
        pts += [(int(xs[0]), int(y)), (int(xs[-1]), int(y))]
    if len(pts) < 3:
        return pixels.copy()
    pts = sorted(set(pts))

    def cross(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    lower, upper = [], []
    for p in pts:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], p) <= 0:
            lower.pop()
        lower.append(p)
    for p in reversed(pts):
        while len(upper) >= 2 and cross(upper[-2], upper[-1], p) <= 0:
            upper.pop()
        upper.append(p)
    poly = lower[:-1] + upper[:-1]
    img = Image.new("L", (pixels.shape[1], pixels.shape[0]), 0)
    ImageDraw.Draw(img).polygon(poly, fill=255, outline=255)
    return np.array(img) > 0


def add_logo_badge(overlay_png: str, footage_top: int, height: int = 104, inset: int = 30,
                   over: Optional[Tuple[int, int, int, int]] = None):
    """
    Puts the SD mark in the top-right corner of the footage, with a soft shadow so it stays
    readable over bright scenes. Same place every video, so viewers learn to spot it.
    over: canvas box of a repost logo we filled in that corner; the mark sits right on that
    spot (and about its size), so the filled patch is hidden under our logo.
    """
    if not LOGO_MARK_PATH.exists():
        print(f"[!] Logo badge skipped: {LOGO_MARK_PATH.name} missing (run make_logo_assets.py)")
        return
    mark = Image.open(LOGO_MARK_PATH).convert("RGBA")
    if over:
        height = max(90, min(150, over[3] - over[1]))
    mark = mark.resize((round(mark.width * height / mark.height), height), Image.Resampling.LANCZOS)
    x, y = CANVAS_WIDTH - inset - mark.width, footage_top + inset
    if over:
        cx, cy = (over[0] + over[2]) // 2, (over[1] + over[3]) // 2
        x = max(8, min(CANVAS_WIDTH - 8 - mark.width, cx - mark.width // 2))
        y = max(footage_top + 8, cy - mark.height // 2)

    alpha = mark.getchannel("A")
    shadow = Image.new("RGBA", mark.size, (0, 0, 0, 0))
    shadow.putalpha(alpha.point(lambda v: int(v * 0.6)))
    pad = 16
    shadow_layer = Image.new("RGBA", (mark.width + 2 * pad, mark.height + 2 * pad), (0, 0, 0, 0))
    shadow_layer.paste(shadow, (pad, pad))
    shadow_layer = shadow_layer.filter(ImageFilter.GaussianBlur(6))

    overlay = Image.open(overlay_png).convert("RGBA")
    layer = Image.new("RGBA", overlay.size, (0, 0, 0, 0))
    layer.alpha_composite(shadow_layer, (x - pad + 3, y - pad + 4))
    layer.alpha_composite(mark, (x, y))
    Image.alpha_composite(overlay, layer).save(overlay_png)


def fitted_height(video_path: str, cropped_px: int = 0) -> int:
    """Height the clip takes once scaled to fit the 1080x1165 window (for caption placement)."""
    try:
        out = subprocess.check_output(
            ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
             "-of", "csv=p=0", str(video_path)], text=True)
        w, h = (int(v) for v in out.strip().splitlines()[0].split(",")[:2])
        h = max(1, h - cropped_px)
        return min(WINDOW_HEIGHT, int(round(CANVAS_WIDTH * h / w)))
    except Exception as e:
        print(f"[!] Could not read clip size ({e}); assuming 16:9")
        return 608


def _probe_size(video_path: str) -> Tuple[int, int]:
    out = subprocess.check_output(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                                   "stream=width,height", "-of", "csv=p=0", str(video_path)], text=True)
    w, h = (int(v) for v in out.strip().splitlines()[0].split(",")[:2])
    return w, h


def _ffpath(path: str) -> str:
    return path.replace("\\", "/").replace(":", "\\:")


def even_rows(top: int, bottom: int) -> Tuple[int, int]:
    """Crop rows ffmpeg keeps exactly for yuv420 video (it rounds odd offsets and heights down)."""
    top += top % 2
    return top, top + (bottom - top) // 2 * 2


def crop_watermark_mask(mask_png: str, top: int, bottom: int, out_png: str) -> Optional[str]:
    """
    The fill mask for the footage rows only (what removelogo sees after the crop). The fill
    stays a few pixels inside the edges, where removelogo has no picture on one side.
    Returns out_png, or None if no watermark is inside the footage.
    """
    m = np.array(Image.open(mask_png).convert("L"))[top:bottom] > 127
    edge = 4
    m[:edge, :] = m[-edge:, :] = False
    m[:, :edge] = m[:, -edge:] = False
    if not m.any():
        return None
    Image.fromarray((m * 255).astype(np.uint8)).save(out_png)
    return out_png


def render_short(
    input_video: str,
    output_video: str,
    title: str,
    crop_top_px: int = 0,
    crop_bottom_px: int = 0,
    auto_crop_letterbox: bool = True,
    add_captions: bool = False,
    ass_file_override: Optional[str] = None,
    watermark_mask: Optional[str] = None,
    logo_badge: bool = True,
    filled_boxes: Optional[List[Tuple[int, int, int, int]]] = None,
    check_image: Optional[str] = None,
):
    """
    Composites the full 1080x1920 video:
    1. Black canvas
    2. Isolates clean video footage (crops out third-party top titles and bottom watermarks)
    3. Fits clean footage centered into the 1080x1165 window
    4. Branded overlay with header, circuit footer, and dynamic orange title bar
    5. Burned-in Whisper subtitles in Startup Bell pill format inside the video area
    """
    temp_dir = tempfile.mkdtemp()
    overlay_png = os.path.join(temp_dir, "overlay.png")
    generate_branded_overlay(title, overlay_png)

    # Subtitles step
    ass_file = None
    if add_captions:
        if ass_file_override and os.path.exists(ass_file_override):
            ass_file = ass_file_override
        else:
            ass_file = os.path.join(temp_dir, "captions.ass")
            try:
                generate_subtitles_whisper(input_video, ass_file)
            except Exception as e:
                print(f"[!] Warning: Subtitle generation failed ({e}), continuing without subtitles.")
                ass_file = None

    print("[*] Rendering video in Startup Daily template...")

    # Detect video boundaries if auto_crop is enabled
    bounds = detect_video_bounds(input_video) if auto_crop_letterbox else None

    video_filters = []
    has_mask = bool(watermark_mask and os.path.exists(watermark_mask))
    if bounds:
        top_y, bot_y, total_h, total_w = bounds
        # Apply any manual fine-tuning offsets
        eff_top = min(total_h - 100, top_y + crop_top_px)
        eff_bot = max(eff_top + 100, bot_y - crop_bottom_px)
        eff_top, eff_bot = even_rows(eff_top, eff_bot)
        crop_h = eff_bot - eff_top
        video_filters.append(f"crop=iw:{crop_h}:0:{eff_top}")
        # Fill the watermark AFTER cutting out the footage: on the full frame the fill also
        # draws from the black/backdrop around the footage and leaves a dark smudge.
        if has_mask:
            cropped = crop_watermark_mask(watermark_mask, eff_top, eff_bot, os.path.join(temp_dir, "mask.png"))
            if cropped:
                video_filters.append(f"removelogo=f='{_ffpath(cropped)}'")
    elif has_mask:
        video_filters.append(f"removelogo=f='{_ffpath(watermark_mask)}'")
    if bounds:
        # Scale clean video to fill width (1080px)
        video_filters.append(ENHANCE_BEFORE_SCALE)
        video_filters.append(f"scale={CANVAS_WIDTH}:-2:flags=lanczos")
        video_filters.append(ENHANCE_AFTER_SCALE)
        rendered_h = int(round(CANVAS_WIDTH * crop_h / max(1, total_w)))
    else:
        # Manual crop if specified
        if crop_top_px > 0 or crop_bottom_px > 0:
            video_filters.append(f"crop=iw:ih-{crop_top_px + crop_bottom_px}:0:{crop_top_px}")
        video_filters.append(ENHANCE_BEFORE_SCALE)
        video_filters.append(f"scale={CANVAS_WIDTH}:{WINDOW_HEIGHT}:force_original_aspect_ratio=decrease:flags=lanczos")
        video_filters.append(ENHANCE_AFTER_SCALE)
        rendered_h = fitted_height(input_video, crop_top_px + crop_bottom_px)

    # Dynamic subtitle placement: sit ~45px inside the bottom of the video frame
    v_display_top = WINDOW_TOP + (WINDOW_HEIGHT - rendered_h) // 2
    v_display_bottom = v_display_top + rendered_h
    # In ASS with bottom alignment (Alignment=2), MarginV is measured from canvas bottom (1920)
    caption_margin_v = CANVAS_HEIGHT - (v_display_bottom - 45)
    # Source pixels -> canvas pixels, for anything placed relative to the footage.
    src_w, src_h = _probe_size(input_video)
    if bounds:
        map_scale, map_top, rows = CANVAS_WIDTH / max(1, total_w), eff_top, (eff_top, eff_bot)
    else:
        shown_h = max(1, src_h - crop_top_px - crop_bottom_px)
        map_scale, map_top = min(CANVAS_WIDTH / max(1, src_w), WINDOW_HEIGHT / shown_h), crop_top_px
        rows = (crop_top_px, crop_top_px + shown_h)
    map_x = (CANVAS_WIDTH - round(src_w * map_scale)) // 2

    def to_canvas(b):
        return (int(map_x + b[0] * map_scale), int(v_display_top + (b[1] - map_top) * map_scale),
                int(map_x + b[2] * map_scale), int(v_display_top + (b[3] - map_top) * map_scale))

    if logo_badge:
        over = None
        # A filled logo in the top-right of the footage (where our mark goes anyway): put the
        # mark on that spot, so the filled patch sits under our logo.
        for b in sorted(filled_boxes or [], key=lambda b: (b[2] - b[0]) * (b[3] - b[1]), reverse=True):
            cx, cy = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
            if cx > 0.6 * src_w and rows[0] <= cy <= rows[0] + 0.3 * (rows[1] - rows[0]):
                over = to_canvas(b)
                break
        add_logo_badge(overlay_png, v_display_top, over=over)
    if ass_file and os.path.exists(ass_file):
        update_ass_margin_v(ass_file, caption_margin_v)

    vf_prep = ",".join(video_filters)
    overlay_png_escaped = overlay_png.replace("\\", "/").replace(":", "\\:")
    
    # Center the clean video within the 1165px video window (y: 295 to 1460)
    # Video sits at (W-w)/2 horizontally, and WINDOW_TOP + (WINDOW_HEIGHT - h)/2 vertically
    filter_complex = (
        f"[0:v]{vf_prep}[v_clean];"
        f"color=c=black:s={CANVAS_WIDTH}x{CANVAS_HEIGHT}:d=1000[bg];"
        f"[bg][v_clean]overlay=(W-w)/2:{WINDOW_TOP}+({WINDOW_HEIGHT}-h)/2:shortest=1[comp1];"
        f"[comp1][1:v]overlay=0:0[comp2]"
    )

    curr_label = "[comp2]"

    if ass_file and os.path.exists(ass_file):
        ass_escaped = ass_file.replace("\\", "/").replace(":", "\\:")
        filter_complex += f";{curr_label}subtitles='{ass_escaped}'[v_out]"
        out_label = "[v_out]"
    else:
        out_label = curr_label

    cmd = [
        "ffmpeg",
        "-i", input_video,
        "-i", overlay_png,
        "-filter_complex", filter_complex,
        "-map", out_label,
        "-map", "0:a?",
        "-c:v", "libx264",
        "-preset", "medium",
        "-crf", "17",
        "-c:a", "aac",
        "-b:a", "192k",
        "-pix_fmt", "yuv420p",
        "-shortest",
        output_video,
        "-y"
    ]

    subprocess.run(cmd, check=True)
    print(f"[+] Render complete: {output_video}")
    if check_image and filled_boxes:
        try:
            make_logo_check(input_video, output_video, filled_boxes, to_canvas, rows, check_image)
        except Exception as e:
            print(f"[!] Logo check picture skipped ({e})")
    return output_video


def _grab_region(video: str, at: float, box: Tuple[int, int, int, int]) -> Image.Image:
    x0, y0, x1, y1 = box
    out = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{at:.2f}", "-i", video, "-frames:v", "1",
                          "-vf", f"crop={x1 - x0}:{y1 - y0}:{x0}:{y0}", "-f", "image2", "-c:v", "png", "pipe:1"],
                         capture_output=True, timeout=60, check=True).stdout
    return Image.open(io.BytesIO(out)).convert("RGB")


def make_logo_check(input_video: str, output_video: str, boxes: List[Tuple[int, int, int, int]], to_canvas,
                    rows: Tuple[int, int], out_jpg: str, moments=(0.12, 0.5, 0.88)) -> str:
    """
    A picture for the review page: each removed logo's spot (with some picture around it) in the
    source and in the finished Short, side by side, at three moments, so the owner can check the
    removal in a second.
    """
    out = subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                                   output_video], text=True)
    dur = float(out.strip())
    src_w, _ = _probe_size(input_video)
    cell, gap, head = 340, 8, 44
    biggest = sorted(boxes, key=lambda b: (b[2] - b[0]) * (b[3] - b[1]), reverse=True)[:2]
    pairs = []
    for x0, y0, x1, y1 in biggest:
        m = max(x1 - x0, y1 - y0) // 2 + 24
        sb = (max(0, x0 - m), max(rows[0], y0 - m), min(src_w, x1 + m), min(rows[1], y1 + m))
        cb = to_canvas(sb)
        cb = (max(0, cb[0]), max(0, cb[1]), min(CANVAS_WIDTH, cb[2]), min(CANVAS_HEIGHT, cb[3]))
        for t in moments:
            before, after = _grab_region(input_video, dur * t, sb), _grab_region(output_video, dur * t, cb)
            h = round(cell * before.height / max(1, before.width))
            pairs.append((before.resize((cell, h), Image.Resampling.LANCZOS), after.resize((cell, h), Image.Resampling.LANCZOS)))
    width = 2 * cell + 3 * gap
    height = head + sum(b.height + gap for b, _ in pairs) + gap
    sheet = Image.new("RGB", (width, height), (17, 17, 20))
    draw = ImageDraw.Draw(sheet)
    font = get_font(22)
    draw.text((gap + 10, 10), "BEFORE", font=font, fill=(161, 161, 170))
    draw.text((2 * gap + cell + 10, 10), "AFTER", font=font, fill=(255, 107, 0))
    y = head
    for before, after in pairs:
        sheet.paste(before, (gap, y))
        sheet.paste(after, (2 * gap + cell, y))
        y += before.height + gap
    sheet.save(out_jpg, quality=86)
    print(f"[*] Logo check picture: {out_jpg}")
    return out_jpg


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Startup Daily Automated Video Generator")
    parser.add_argument("--url", help="URL of source video to download")
    parser.add_argument("--file", help="Path to local video file")
    parser.add_argument("--title", required=True, help="Episode title to display on the orange bar")
    parser.add_argument("--crop-bottom", type=int, default=0, help="Pixels to crop off bottom of source video (removes watermarks)")
    parser.add_argument("--captions", action="store_true", help="Auto-transcribe and burn captions via Whisper")
    parser.add_argument("--no-logo", action="store_true", help="Leave the Startup Daily badge off the footage")
    parser.add_argument("--out", default=str(OUTPUT_DIR / "startup_daily_short.mp4"), help="Output video path")

    args = parser.parse_args()

    if not args.url and not args.file:
        print("[!] Error: Specify either --url <link> or --file <path>")
        sys.exit(1)

    input_file = args.file
    if args.url:
        temp_input = os.path.join(tempfile.gettempdir(), "source_video.mp4")
        download_source_video(args.url, temp_input)
        input_file = temp_input

    render_short(
        input_video=input_file,
        output_video=args.out,
        title=args.title,
        crop_bottom_px=args.crop_bottom,
        add_captions=args.captions,
        logo_badge=not args.no_logo
    )
