"""
Autopilot memory, one SQLite file at <repo>/data/autopilot.db (git-ignored):

- sources:  every Short seen on the watched channels, with its views and how far it beat
            that channel's usual views (outlier). status: new | used | skipped
- channels: per watched channel, the median views of its Shorts and when it was scanned
- items:    each Short the autopilot made, as a JSON blob; status:
            making | review | revising | scheduling | approved (waiting for Postiz) | scheduled | rejected | failed
- kv:       small flags (last run day, last yt-dlp update, last results snapshot)
"""

import json
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from app.core.config import REPO_ROOT

DATA_DIR = REPO_ROOT / "data"
DB_PATH = DATA_DIR / "autopilot.db"
_lock = threading.RLock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS sources (
    video_id    TEXT PRIMARY KEY,
    channel_id  TEXT,
    channel     TEXT,
    title       TEXT,
    description TEXT,
    views       INTEGER,
    published   TEXT,
    duration    INTEGER,
    outlier     REAL DEFAULT 0,
    status      TEXT DEFAULT 'new',
    note        TEXT,
    updated_at  TEXT
);
CREATE INDEX IF NOT EXISTS sources_pick ON sources(status, outlier);
CREATE TABLE IF NOT EXISTS channels (
    channel_id     TEXT PRIMARY KEY,
    handle         TEXT,
    name           TEXT,
    median_views   REAL,
    shorts         INTEGER,
    last_full_scan TEXT,
    last_scan      TEXT
);
CREATE TABLE IF NOT EXISTS items (
    id         TEXT PRIMARY KEY,
    created_at TEXT,
    updated_at TEXT,
    status     TEXT,
    data       TEXT
);
CREATE INDEX IF NOT EXISTS items_status ON items(status, created_at);
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT);
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def connect(path: Optional[Path] = None) -> sqlite3.Connection:
    db = path or DB_PATH
    db.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db, check_same_thread=False, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn


_conn: Optional[sqlite3.Connection] = None


def db() -> sqlite3.Connection:
    global _conn
    with _lock:
        if _conn is None:
            _conn = connect()
        return _conn


def use_database(path: Path) -> None:
    """Tests point the store at a throwaway file."""
    global _conn
    with _lock:
        _conn = connect(path)


# ---------- kv ----------

def kv_get(key: str, default: Any = None) -> Any:
    with _lock:
        row = db().execute("SELECT v FROM kv WHERE k = ?", (key,)).fetchone()
    return json.loads(row["v"]) if row else default


def kv_set(key: str, value: Any) -> None:
    with _lock:
        db().execute("INSERT INTO kv (k, v) VALUES (?, ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v",
                     (key, json.dumps(value)))
        db().commit()


# ---------- items ----------

def new_item(**fields: Any) -> dict:
    item = {"id": uuid.uuid4().hex[:10], "created_at": now_iso(), "status": "making",
            "log": [], "feedback": [], **fields}
    save_item(item)
    return item


def save_item(item: dict) -> dict:
    item["updated_at"] = now_iso()
    with _lock:
        db().execute(
            "INSERT INTO items (id, created_at, updated_at, status, data) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET updated_at = excluded.updated_at, status = excluded.status, data = excluded.data",
            (item["id"], item["created_at"], item["updated_at"], item["status"], json.dumps(item)))
        db().commit()
    return item


def get_item(item_id: str) -> Optional[dict]:
    with _lock:
        row = db().execute("SELECT data FROM items WHERE id = ?", (item_id,)).fetchone()
    return json.loads(row["data"]) if row else None


def delete_item(item_id: str) -> None:
    with _lock:
        db().execute("DELETE FROM items WHERE id = ?", (item_id,))
        db().commit()


def list_items(statuses: Optional[list[str]] = None, limit: int = 100) -> list[dict]:
    with _lock:
        if statuses:
            marks = ",".join("?" for _ in statuses)
            rows = db().execute(f"SELECT data FROM items WHERE status IN ({marks}) ORDER BY created_at DESC LIMIT ?",
                                (*statuses, limit)).fetchall()
        else:
            rows = db().execute("SELECT data FROM items ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
    return [json.loads(r["data"]) for r in rows]


def count_items() -> dict:
    with _lock:
        rows = db().execute("SELECT status, COUNT(*) AS n FROM items GROUP BY status").fetchall()
    return {r["status"]: r["n"] for r in rows}


# ---------- sources & channels ----------

def upsert_sources(rows: list[dict]) -> None:
    """Insert new Shorts and refresh views/titles of known ones; never resets their status."""
    stamp = now_iso()
    with _lock:
        db().executemany(
            "INSERT INTO sources (video_id, channel_id, channel, title, description, views, published, duration, updated_at) "
            "VALUES (:video_id, :channel_id, :channel, :title, :description, :views, :published, :duration, :stamp) "
            "ON CONFLICT(video_id) DO UPDATE SET views = excluded.views, title = excluded.title, "
            "description = excluded.description, updated_at = excluded.updated_at",
            [{**r, "stamp": stamp} for r in rows])
        db().commit()


def set_channel_stats(channel_id: str, handle: str, name: str, full_scan: bool) -> float:
    """Recomputes the channel's median Short views and every Short's outlier score. Returns the median."""
    with _lock:
        views = [r["views"] for r in db().execute(
            "SELECT views FROM sources WHERE channel_id = ? AND duration <= 180 ORDER BY views", (channel_id,))]
        median = float(views[len(views) // 2]) if views else 0.0
        stamp = now_iso()
        db().execute(
            "INSERT INTO channels (channel_id, handle, name, median_views, shorts, last_full_scan, last_scan) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(channel_id) DO UPDATE SET handle = excluded.handle, "
            "name = excluded.name, median_views = excluded.median_views, shorts = excluded.shorts, "
            "last_scan = excluded.last_scan, last_full_scan = COALESCE(?, channels.last_full_scan)",
            (channel_id, handle, name, median, len(views), stamp if full_scan else None, stamp,
             stamp if full_scan else None))
        if median > 0:
            db().execute("UPDATE sources SET outlier = views / ? WHERE channel_id = ?", (median, channel_id))
        db().commit()
    return median


def get_channel(channel_id: str) -> Optional[dict]:
    with _lock:
        row = db().execute("SELECT * FROM channels WHERE channel_id = ?", (channel_id,)).fetchone()
    return dict(row) if row else None


def list_channels() -> list[dict]:
    with _lock:
        return [dict(r) for r in db().execute("SELECT * FROM channels ORDER BY name")]


def candidate_pool(min_outlier: float, min_views: int, limit: int) -> list[dict]:
    with _lock:
        rows = db().execute(
            "SELECT * FROM sources WHERE status = 'new' AND duration BETWEEN 12 AND 180 "
            "AND outlier >= ? AND views >= ? ORDER BY outlier DESC LIMIT ?",
            (min_outlier, min_views, limit)).fetchall()
    return [dict(r) for r in rows]


def get_source(video_id: str) -> Optional[dict]:
    with _lock:
        row = db().execute("SELECT * FROM sources WHERE video_id = ?", (video_id,)).fetchone()
    return dict(row) if row else None


def mark_source(video_id: str, status: str, note: str = "") -> None:
    with _lock:
        db().execute("UPDATE sources SET status = ?, note = ?, updated_at = ? WHERE video_id = ?",
                     (status, note[:500], now_iso(), video_id))
        db().commit()


def source_counts() -> dict:
    with _lock:
        rows = db().execute("SELECT status, COUNT(*) AS n FROM sources GROUP BY status").fetchall()
    return {r["status"]: r["n"] for r in rows}
