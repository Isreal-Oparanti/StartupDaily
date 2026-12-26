"""Small YouTube Data API v3 client (API key only, read-only public data)."""

import re
import time
from typing import Iterable, Optional

import requests

from app.core.config import get_settings

API = "https://www.googleapis.com/youtube/v3"


class YouTubeError(RuntimeError):
    pass


def _key() -> str:
    key = get_settings().youtube_data_api_key_value
    if not key:
        raise YouTubeError("YOUTUBE_DATA_API_KEY is not set")
    return key


def get(path: str, **params) -> dict:
    # A dropped connection (Wi-Fi waking up, a reset) is retried before giving up.
    for attempt in range(3):
        try:
            resp = requests.get(f"{API}/{path}", params={**params, "key": _key()}, timeout=20)
            break
        except (requests.ConnectionError, requests.Timeout):
            if attempt == 2:
                raise
            time.sleep(10 * (attempt + 1))
    if resp.status_code != 200:
        try:
            reason = resp.json()["error"]["message"]
        except Exception:
            reason = resp.text[:200]
        raise YouTubeError(f"YouTube API {path} failed ({resp.status_code}): {reason}")
    return resp.json()


def parse_duration(iso: str) -> int:
    """ISO 8601 'PT1M23S' -> 83 seconds."""
    m = re.match(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", iso or "")
    if not m:
        return 0
    d, h, mi, s = (int(x or 0) for x in m.groups())
    return d * 86400 + h * 3600 + mi * 60 + s


def channel_by_handle(handle: str) -> Optional[dict]:
    items = get("channels", part="snippet,contentDetails,statistics", forHandle=handle).get("items", [])
    if not items:
        return None
    it = items[0]
    return {"id": it["id"], "name": it["snippet"]["title"],
            "uploads": it["contentDetails"]["relatedPlaylists"]["uploads"],
            "subscribers": int(it["statistics"].get("subscriberCount", 0) or 0)}


def upload_ids(uploads_playlist: str, max_pages: int) -> list[str]:
    """Newest-first video ids from a channel's uploads playlist (50 per page, 1 quota unit each)."""
    ids, token = [], None
    for _ in range(max_pages):
        params = {"part": "contentDetails", "playlistId": uploads_playlist, "maxResults": 50}
        if token:
            params["pageToken"] = token
        page = get("playlistItems", **params)
        ids += [it["contentDetails"]["videoId"] for it in page.get("items", [])]
        token = page.get("nextPageToken")
        if not token:
            break
    return ids


def videos(ids: Iterable[str]) -> list[dict]:
    """Snippet, stats and duration for any number of ids (50 per call, 1 unit each)."""
    ids = list(dict.fromkeys(i for i in ids if i))
    out = []
    for i in range(0, len(ids), 50):
        page = get("videos", part="snippet,statistics,contentDetails", id=",".join(ids[i:i + 50]))
        for it in page.get("items", []):
            sn, st = it["snippet"], it.get("statistics", {})
            out.append({
                "video_id": it["id"],
                "channel_id": sn.get("channelId", ""),
                "channel": sn.get("channelTitle", ""),
                "title": sn.get("title", ""),
                "description": sn.get("description", "")[:3000],
                "published": sn.get("publishedAt", "")[:10],
                "duration": parse_duration(it.get("contentDetails", {}).get("duration", "")),
                "views": int(st.get("viewCount", 0) or 0),
                "likes": int(st.get("likeCount", 0) or 0),
            })
    return out


def search_video_ids(query: str, max_results: int = 8) -> list[str]:
    """Search (100 quota units per call): ids in relevance order."""
    page = get("search", part="snippet", q=query, type="video", maxResults=max_results,
               relevanceLanguage="en", safeSearch="none")
    return [it["id"]["videoId"] for it in page.get("items", []) if it.get("id", {}).get("videoId")]
