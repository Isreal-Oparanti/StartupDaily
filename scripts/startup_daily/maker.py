"""
Startup Daily - Automated Video Pipeline
Takes raw video clips (URL or local file), crops watermarks, fits into the 
Startup Daily branded 9:16 template, dynamically prints episode title on the orange bar,
generates styled captions, and optionally schedules via Postiz.
"""

import os
import sys
import argparse
import subprocess
import tempfile
import json
from pathlib import Path
from typing import Optional, Tuple, List
from PIL import Image, ImageDraw, ImageFont
import numpy as np

ASSETS_DIR = Path(__file__).parent / "assets"
TEMPLATE_PATH = ASSETS_DIR / "template.png"
OUTPUT_DIR = Path(__file__).parent / "output"
OUTPUT_DIR.mkdir(exist_ok=True)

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


def get_font(size: int):
    """Finds a bold, punchy font available on the system."""
    font_candidates = [
        r"C:\Windows\Fonts\ariblk.ttf",   # Arial Black
        r"C:\Windows\Fonts\impact.ttf",   # Impact
        r"C:\Windows\Fonts\arialbd.ttf",  # Arial Bold
        r"C:\Windows\Fonts\segoeuib.ttf", # Segoe UI Bold
    ]
    for p in font_candidates:
        if os.path.exists(p):
            try:
                return ImageFont.truetype(p, size)
            except Exception:
                continue
    return ImageFont.load_default()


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

        # Dynamic font sizing to fit the orange bar
        target_w = TITLE_BAR_RIGHT - TITLE_BAR_LEFT
        target_h = TITLE_BAR_HEIGHT
        font_size = 44
        font = get_font(font_size)

        while font_size > 22:
            font = get_font(font_size)
            bbox = font.getbbox(title_clean)
            w = bbox[2] - bbox[0]
            h = bbox[3] - bbox[1]
            if w <= target_w * 0.88 and h <= target_h * 0.7:
                break
            font_size -= 2

        # Center horizontally and vertically within the orange banner
        x = TITLE_BAR_LEFT + (target_w - w) / 2
        y = TITLE_BAR_TOP + (target_h - h) / 2 - bbox[1]

        # Draw white title
        draw.text((x, y), title_clean, fill="white", font=font)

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
        cmd = [
            "yt-dlp",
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


def transcribe_video_with_whisper(video_path: str, ass_path: Optional[str] = None, margin_v: int = 785) -> tuple[str, list]:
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

    model = whisper.load_model("base")
    result = model.transcribe(video_path, word_timestamps=True, fp16=False)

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
            # Sample 4 frames across the clip to capture full active luminance envelope
            timestamps = [dur * 0.15, dur * 0.35, dur * 0.65, dur * 0.85]
            max_row_mean = np.zeros(h)
            max_row_peak = np.zeros(h)

            for i, ts in enumerate(timestamps):
                f_path = os.path.join(td, f"frame_{i}.png")
                subprocess.run(['ffmpeg', '-ss', str(ts), '-i', str(video_path), '-vframes', '1', f_path, '-y'], capture_output=True)
                if os.path.exists(f_path):
                    arr = np.array(Image.open(f_path).convert('RGB'), dtype=float)
                    row_means = arr.mean(axis=(1, 2))
                    row_peaks = arr.max(axis=(1, 2))
                    max_row_mean = np.maximum(max_row_mean, row_means)
                    max_row_peak = np.maximum(max_row_peak, row_peaks)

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
                print("[*] Detected native full-height vertical video; preserving full canvas.")
                return None

            # 1px inward safety inset to eliminate edge aliasing
            crop_top = v_top + 1
            crop_bot = v_bot - 1
            print(f"[*] Detected exact genuine video bounds: y={crop_top} to y={crop_bot} (height={crop_bot - crop_top}, width={w})")
            return crop_top, crop_bot, h, w
    except Exception as e:
        print(f"[!] Exact video boundary detection skipped ({e})")

    return None


def render_short(
    input_video: str,
    output_video: str,
    title: str,
    crop_top_px: int = 0,
    crop_bottom_px: int = 0,
    auto_crop_letterbox: bool = True,
    add_captions: bool = False,
    ass_file_override: Optional[str] = None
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
    if bounds:
        top_y, bot_y, total_h, total_w = bounds
        # Apply any manual fine-tuning offsets
        eff_top = min(total_h - 100, top_y + crop_top_px)
        eff_bot = max(eff_top + 100, bot_y - crop_bottom_px)
        crop_h = eff_bot - eff_top
        video_filters.append(f"crop=iw:{crop_h}:0:{eff_top}")
        # Scale clean video to fill width (1080px)
        video_filters.append(f"scale={CANVAS_WIDTH}:-2")
        rendered_h = int(round(CANVAS_WIDTH * crop_h / max(1, total_w)))
    else:
        # Manual crop if specified
        if crop_top_px > 0 or crop_bottom_px > 0:
            video_filters.append(f"crop=iw:ih-{crop_top_px + crop_bottom_px}:0:{crop_top_px}")
        video_filters.append(f"scale={CANVAS_WIDTH}:{WINDOW_HEIGHT}:force_original_aspect_ratio=decrease")
        rendered_h = 608  # Default 16:9 estimate

    # Dynamic subtitle placement: sit ~45px inside the bottom of the video frame
    v_display_top = WINDOW_TOP + (WINDOW_HEIGHT - rendered_h) // 2
    v_display_bottom = v_display_top + rendered_h
    # In ASS with bottom alignment (Alignment=2), MarginV is measured from canvas bottom (1920)
    caption_margin_v = CANVAS_HEIGHT - (v_display_bottom - 45)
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
        "-preset", "fast",
        "-crf", "18",
        "-c:a", "aac",
        "-b:a", "192k",
        "-pix_fmt", "yuv420p",
        "-shortest",
        output_video,
        "-y"
    ]

    subprocess.run(cmd, check=True)
    print(f"[+] Render complete: {output_video}")
    return output_video


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Startup Daily Automated Video Generator")
    parser.add_argument("--url", help="URL of source video to download")
    parser.add_argument("--file", help="Path to local video file")
    parser.add_argument("--title", required=True, help="Episode title to display on the orange bar")
    parser.add_argument("--crop-bottom", type=int, default=0, help="Pixels to crop off bottom of source video (removes watermarks)")
    parser.add_argument("--captions", action="store_true", help="Auto-transcribe and burn captions via Whisper")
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
        add_captions=args.captions
    )
