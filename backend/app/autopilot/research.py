"""
Finds proven moments: Shorts on the watched channels that beat that channel's usual views
by a wide margin. The evidence is the views, not a guess about what might work.
"""

import json
import math
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional

from app.autopilot import store, youtube
from app.core.config import REPO_ROOT, get_settings

CHANNELS_FILE = REPO_ROOT / "config" / "channels.json"

# A Short must beat its channel's median views this many times, and have at least this many views.
MIN_OUTLIER = 4.0
MIN_VIEWS = 15_000
FULL_SCAN_EVERY = timedelta(days=7)


def watched_channels() -> list[dict]:
    try:
        data = json.loads(CHANNELS_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    return [c for c in data.get("channels", []) if c.get("enabled", True) and c.get("handle")]


def refresh_sources(log: Callable[[str], None] = print) -> None:
    """Scans each watched channel: the whole catalogue once a week, the newest 100 uploads otherwise."""
    for ch in watched_channels():
        handle = ch["handle"]
        try:
            info = youtube.channel_by_handle(handle)
            if not info:
                log(f"Channel {handle} not found on YouTube; check config/channels.json.")
                continue
            known = store.get_channel(info["id"])
            last_full = known and known.get("last_full_scan")
            full = not last_full or datetime.now(timezone.utc) - _parse(last_full) > FULL_SCAN_EVERY
            ids = youtube.upload_ids(info["uploads"], max_pages=60 if full else 2)
            rows = [v for v in youtube.videos(ids) if v["duration"] <= 180]
            store.upsert_sources([{k: v[k] for k in ("video_id", "channel_id", "channel", "title", "description",
                                                     "views", "published", "duration")} for v in rows])
            median = store.set_channel_stats(info["id"], handle, info["name"], full)
            log(f"{info['name']}: {'full catalogue' if full else 'newest uploads'} scanned, "
                f"{len(rows)} Shorts, a typical one gets {int(median):,} views.")
        except youtube.YouTubeError as e:
            log(f"Could not scan {handle}: {e}")


def _parse(stamp: str) -> datetime:
    return datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def score(src: dict) -> float:
    """Mostly how far it beat its channel, then raw views as a tie-breaker."""
    return math.log2(max(1.0, src["outlier"])) + 0.5 * math.log10(max(1, src["views"]) / 10_000)


_NAME = re.compile(r"\b([A-Z][a-z]+(?:\s+[A-Z][a-z]+)+)\b")


def _names(title: str) -> set[str]:
    return {m.lower() for m in _NAME.findall(title)}


def pick_candidates(n: int, llm: Optional[Callable[[str], str]] = None, exclude: set[str] = frozenset(),
                    log: Callable[[str], None] = print) -> list[dict]:
    """
    The best n unused proven Shorts. Gemini chooses among the top 30 by score, told what the owner
    rejected or asked to change before and what we already made, so picks learn from feedback.
    Falls back to plain score order with one Short per speaker.
    """
    pool = [s for s in store.candidate_pool(MIN_OUTLIER, MIN_VIEWS, 120) if s["video_id"] not in exclude]
    pool.sort(key=score, reverse=True)
    pool = pool[:30]
    if not pool:
        return []

    if llm:
        try:
            chosen = _llm_pick(pool, n, llm)
            if chosen:
                return chosen
        except Exception as e:
            log(f"AI pick failed ({e}); using the view ranking.")

    picked, seen_names = [], set()
    for s in pool:
        names = _names(s["title"])
        if names & seen_names:
            continue
        picked.append(s)
        seen_names |= names
        if len(picked) == n:
            break
    return picked


def _llm_pick(pool: list[dict], n: int, llm: Callable[[str], str]) -> list[dict]:
    lessons = feedback_lessons()
    made = [i.get("hook_title") or i.get("source_title", "") for i in store.list_items(limit=25)]
    lines = "\n".join(f"{i + 1}. [{s['video_id']}] \"{s['title']}\" ({s['channel']}, {s['views']:,} views, "
                      f"{s['outlier']:.0f}x that channel's usual, {s['duration']}s)" for i, s in enumerate(pool))
    prompt = f"""You choose clips for Startup Daily, a YouTube Shorts channel of founder and investor wisdom.
Below are Shorts that other channels posted and that did far better than their usual. Choose the {n} best to remake today.

Prefer: famous founders/investors, one clear counterintuitive or practical idea, strong opening line.
Spread the picks: no two with the same person, and avoid people we used in the last few days.
Avoid: politics, news that has gone stale, clips that only make sense with outside context.

What the owner said about earlier picks (follow it):
{chr(10).join('- ' + l for l in lessons) or '- nothing yet'}

Already made recently: {', '.join(made) or 'nothing yet'}

Candidates:
{lines}

Return ONLY JSON: [{{"id": "<video id>", "why": "<one short reason>"}}] with exactly {n} entries, best first."""
    raw = llm(prompt).strip().removeprefix("```json").removeprefix("```").removesuffix("```").strip()
    by_id = {s["video_id"]: s for s in pool}
    out = []
    for entry in json.loads(raw):
        s = by_id.get(str(entry.get("id", "")).strip())
        if s and s not in out:
            out.append({**s, "why": str(entry.get("why", ""))[:200]})
    return out[:n]


def feedback_lessons(limit: int = 12) -> list[str]:
    """The owner's recent rejection reasons and change requests, newest first."""
    lessons = []
    for item in store.list_items(limit=60):
        for fb in reversed(item.get("feedback", [])):
            text = (fb.get("text") or "").strip()
            if text:
                kind = "Rejected" if fb.get("kind") == "reject" else "Asked to change"
                lessons.append(f"{kind} \"{item.get('hook_title') or item.get('source_title')}\": {text[:200]}")
    return lessons[:limit]


def own_channel_results(limit: int = 8) -> list[dict]:
    """Views of our own newest uploads, for the daily email."""
    settings = get_settings()
    if not settings.own_channel_id:
        return []
    uploads = "UU" + settings.own_channel_id[2:]
    vids = youtube.videos(youtube.upload_ids(uploads, max_pages=1)[:limit])
    return sorted(vids, key=lambda v: v["published"], reverse=True)
