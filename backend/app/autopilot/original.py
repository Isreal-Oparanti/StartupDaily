"""
Finds the original long video a Short was cut from, and the exact moment in it.

1. Candidates: "Full video:" links in the Short's description, then YouTube searches
   (Gemini writes the queries from the title, description and what is said).
2. Proof: each candidate's English captions are matched word-for-word against the Short's.
   Only a candidate whose captions contain most of the Short's 3-word phrases, in order,
   counts, so a different talk by the same person is never used.
3. The matched minute is downloaded from the original in up to 1080p.
"""

import json
import re
import subprocess
import tempfile
import time
from collections import Counter
from pathlib import Path
from typing import Callable, Optional

from app.autopilot import youtube

try:
    from maker import YTDLP
except ImportError:  # tests import this module without the scripts folder on the path
    YTDLP = ["yt-dlp", "--no-warnings"]

# YouTube sometimes asks the default client to "confirm you're not a bot". These other
# clients usually still get through; android_vr has captions but only low-quality video.
CAPTION_ROUTES = [[], ["--extractor-args", "youtube:player_client=android_vr"],
                  ["--extractor-args", "youtube:player_client=web_safari"]]
VIDEO_ROUTES = [[], ["--extractor-args", "youtube:player_client=web_safari"],
                ["--extractor-args", "youtube:player_client=tv"], []]
BLOCKED = ("not a bot", "HTTP Error 403", "403 Forbidden", "Requested format is not available", "HTTP Error 429",
           "DRM protected", "Sign in to confirm")  # all seen as temporary refusals for one client

MIN_MATCH = 0.45          # share of the Short's 3-word phrases that must be found in the original
MAX_CAPTION_CHECKS = 6    # candidates checked per Short (each is one caption download)
LONG_ENOUGH = 181         # seconds; anything shorter is another Short, not the original

Words = list[tuple[str, float]]


def run_ytdlp(args: list[str], routes: list[list[str]], timeout: int, log: Callable[[str], None] = print) -> subprocess.CompletedProcess:
    res = None
    for n, route in enumerate(routes):
        res = subprocess.run(YTDLP + route + args, capture_output=True, encoding="utf-8", errors="replace", timeout=timeout)
        if res.returncode == 0:
            return res
        err = res.stderr or res.stdout
        if not any(b in err for b in BLOCKED):
            return res
        if n + 1 < len(routes):
            log("YouTube blocked that request; trying another way in...")
            time.sleep(4 + 6 * n)
    return res


# ---------- captions ----------

def _norm(text: str) -> list[str]:
    return [w.replace("'", "") for w in re.findall(r"[a-z0-9']+", text.lower().replace("’", "'"))]


def words_from_json3(data: dict) -> Words:
    out: Words = []
    for ev in data.get("events", []):
        t0 = ev.get("tStartMs", 0)
        for seg in ev.get("segs", []) or []:
            for w in _norm(seg.get("utf8", "")):
                out.append((w, (t0 + seg.get("tOffsetMs", 0)) / 1000))
    return out


def words_from_whisper(segments: list) -> Words:
    out: Words = []
    for seg in segments:
        for w in seg.get("words", []) or []:
            for token in _norm(w.get("word", "")):
                out.append((token, float(w.get("start", seg.get("start", 0)))))
    return out


def fetch_caption_words(video_id: str, log: Callable[[str], None] = print) -> Optional[Words]:
    """English captions (manual or automatic) with a time per word, or None."""
    with tempfile.TemporaryDirectory() as tmp:
        res = run_ytdlp(["--skip-download", "--ignore-no-formats-error", "--write-subs", "--write-auto-subs",
                         "--sub-langs", "en.*,en", "--sub-format", "json3", "-o", str(Path(tmp) / "%(id)s"),
                         f"https://www.youtube.com/watch?v={video_id}"], CAPTION_ROUTES, timeout=90, log=log)
        files = sorted(Path(tmp).glob("*.json3"), key=lambda p: ("orig" in p.name, len(p.name)))
        for f in files:
            try:
                words = words_from_json3(json.loads(f.read_text(encoding="utf-8")))
            except Exception:
                continue
            if len(words) >= 20:
                return words
        if res is not None and res.returncode != 0:
            log(f"No captions for {video_id}: {(res.stderr or '').strip().splitlines()[-1:]}")
    return None


# ---------- matching ----------

def align(short: Words, long: Words, n: int = 3) -> Optional[dict]:
    """
    Where the Short's words sit in the long video. Every shared 3-word phrase votes for an offset;
    the winning offset's phrases give the share matched and the start/end times in the original.
    """
    if len(short) < n + 5 or len(long) < n:
        return None
    index: dict[tuple, list[int]] = {}
    for i in range(len(long) - n + 1):
        index.setdefault(tuple(w for w, _ in long[i:i + n]), []).append(i)

    bucket = 25
    votes: Counter = Counter()
    pairs = []
    for j in range(len(short) - n + 1):
        for i in index.get(tuple(w for w, _ in short[j:j + n]), []):
            votes[(i - j) // bucket] += 1
            pairs.append((i, j))
    if not votes:
        return None
    best = max(votes, key=lambda b: votes[b] + votes.get(b - 1, 0) + votes.get(b + 1, 0))
    hits = [(i, j) for i, j in pairs if abs((i - j) // bucket - best) <= 1]
    ratio = len({j for _, j in hits}) / (len(short) - n + 1)
    i0 = min(i for i, _ in hits)
    i1 = max(i for i, _ in hits) + n - 1
    start = long[i0][1]
    end = long[i1 + 1][1] if i1 + 1 < len(long) else long[i1][1] + 0.8
    return {"ratio": round(ratio, 3), "start": round(start, 2), "end": round(end, 2),
            "last": round(long[i1][1], 2),                                    # last matched word starts
            "prev": round(long[i0 - 1][1], 2) if i0 > 0 else None,             # word before the clip
            "next": round(long[i1 + 1][1], 2) if i1 + 1 < len(long) else None} # word after the clip


def cut_bounds(m: dict) -> tuple[float, float]:
    """
    Where to cut the original. Caption times mark when a word starts and are often a few tenths
    late, so start just after the previous word (up to 0.8 s early) and stop just before the next.
    """
    first, last = m["start"], m.get("last", m["end"])
    start = max(m["prev"] + 0.3, first - 0.8) if m.get("prev") is not None else first - 0.8
    end = min(m["next"] - 0.05, last + 1.5) if m.get("next") is not None else last + 1.2
    return max(0.0, round(start, 2)), round(max(end, last + 0.4), 2)


# ---------- finding the original ----------

def description_links(description: str, exclude: str) -> list[str]:
    ids = re.findall(r"(?:youtube\.com/(?:watch\?v=|live/|embed/)|youtu\.be/)([A-Za-z0-9_-]{11})", description or "")
    return [i for i in dict.fromkeys(ids) if i != exclude]


def search_queries(src: dict, transcript: str, llm: Optional[Callable[[str], str]], log: Callable[[str], None] = print) -> list[str]:
    title = " ".join(w for w in src.get("title", "").split() if not w.startswith("#"))
    fallback = [f"{title} full interview"]
    if not llm:
        return fallback
    prompt = f"""This YouTube Short is a clip cut from a longer video (an interview, podcast, talk or keynote).
Write up to 3 YouTube search queries most likely to find the ORIGINAL full-length video.
Use the speaker's name and distinctive words they say. If you know which interview, show, event or year it is from, include that.

Short title: {title}
Short description: {src.get('description', '')[:500]}
What is said: {transcript[:700]}

Return ONLY JSON: {{"queries": ["...", "..."]}}"""
    try:
        raw = llm(prompt).strip().removeprefix("```json").removeprefix("```").removesuffix("```").strip()
        queries = [q.strip() for q in json.loads(raw).get("queries", []) if isinstance(q, str) and q.strip()]
        return queries[:3] or fallback
    except Exception as e:
        log(f"Search query writing failed ({e}); searching by title.")
        return fallback


def find_original(src: dict, short_words: Words, transcript: str, llm: Optional[Callable[[str], str]] = None,
                  skip_channels: set[str] = frozenset(), log: Callable[[str], None] = print) -> Optional[dict]:
    """Returns {video_id, title, channel, duration, start, end, ratio, found_by} or None."""
    checked: set[str] = {src["video_id"]}
    budget = [MAX_CAPTION_CHECKS]

    def check(ids: list[str], found_by: str) -> Optional[dict]:
        fresh = [i for i in ids if i not in checked]
        if not fresh:
            return None
        try:
            metas = {m["video_id"]: m for m in youtube.videos(fresh)}
        except youtube.YouTubeError as e:
            log(f"Could not look up candidates: {e}")
            return None
        for vid in fresh:
            checked.add(vid)
            meta = metas.get(vid)
            if not meta or meta["duration"] < LONG_ENOUGH or meta["channel_id"] in skip_channels:
                continue
            if budget[0] <= 0:
                return None
            budget[0] -= 1
            words = fetch_caption_words(vid, log)
            if not words:
                continue
            m = align(short_words, words)
            if not m:
                continue
            span = m["end"] - m["start"]
            log(f"  {meta['title'][:70]!r}: {int(m['ratio'] * 100)}% of the words match")
            if m["ratio"] >= MIN_MATCH and span <= max(src["duration"] * 1.6, src["duration"] + 25):
                return {"video_id": vid, "title": meta["title"], "channel": meta["channel"],
                        "duration": meta["duration"], "views": meta["views"], "found_by": found_by, **m}
        return None

    links = description_links(src.get("description", ""), src["video_id"])
    if links:
        log(f"The description links {len(links)} video(s); checking them first.")
        hit = check(links, "description link")
        if hit:
            return hit

    for q in search_queries(src, transcript, llm, log):
        log(f"Searching YouTube: {q!r}")
        try:
            ids = youtube.search_video_ids(q)
        except youtube.YouTubeError as e:
            log(f"Search failed: {e}")
            break
        hit = check(ids, f"search: {q}")
        if hit or budget[0] <= 0:
            return hit
    return None


def download_section(video_id: str, start: float, end: float, out_path: Path, log: Callable[[str], None] = print) -> Path:
    """Exactly start..end of the original, best quality up to 1080p, as mp4."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    stem = out_path.with_suffix("")
    res = run_ytdlp([
        "-f", "bv*[height<=1080][vcodec^=avc1]+ba[ext=m4a]/bv*[height<=1080]+ba/b[height<=1080]/b",
        "--download-sections", f"*{max(0.0, start):.2f}-{end:.2f}", "--force-keyframes-at-cuts",
        "--downloader-args", "ffmpeg_o:-crf 15 -preset veryfast",
        "--merge-output-format", "mp4", "--force-overwrites", "--no-playlist", "--retries", "3",
        "-o", f"{stem}.%(ext)s", f"https://www.youtube.com/watch?v={video_id}",
    ], VIDEO_ROUTES, timeout=1800, log=log)
    if res.returncode != 0 or not out_path.exists():
        lines = [l for l in (res.stderr or "").splitlines() if "ERROR" in l]
        raise RuntimeError("Original download failed: " + (lines[-1] if lines else (res.stderr or "")[-300:]))
    return out_path
