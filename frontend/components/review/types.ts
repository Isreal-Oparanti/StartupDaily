export type ItemStatus = "making" | "review" | "revising" | "scheduling" | "approved" | "scheduled" | "rejected" | "failed";

export type Original = {
  video_id: string;
  title: string;
  channel: string;
  duration: number;
  views: number;
  start: number;
  end: number;
  ratio: number;
  found_by: string;
};

export type Feedback = { kind: "changes" | "reject" | "approve"; text: string; at: string; result?: string };

export type Item = {
  id: string;
  created_at: string;
  updated_at: string;
  status: ItemStatus;
  source_id: string;
  source_url: string;
  source_title: string;
  source_channel: string;
  source_views: number;
  source_outlier: number;
  source_duration: number;
  why?: string;
  mode: "original" | "refurbish" | null;
  original: Original | null;
  original_unavailable?: Original | null;
  clip_start?: number;
  clip_end?: number;
  clip_height?: number;
  speaker?: string;
  hook_title?: string;
  meta?: { title: string; synopsis: string; hashtags: string[]; tags: string[] };
  settings?: { captions: boolean | null; remove_watermark: boolean; logo: boolean };
  output_filename?: string;
  video_url?: string;
  feedback: Feedback[];
  scheduled_at?: string | null;
  scheduled_human?: string | null;
  postiz_preview_url?: string | null;
  error?: string | null;
  log?: string[];
  next_slot_human?: string;
};

export type Overview = {
  enabled: boolean;
  paused: boolean;
  run_at: string;
  per_day: number;
  post_slots: string;
  next_run_at: string | null;
  next_slot: string;
  run: { running: boolean; trigger?: string; started_at?: string; finished_at?: string; made?: number; failed?: number; log?: string[] };
  counts: Record<string, number>;
  sources: Record<string, number>;
  pool: number;
  channels: { channel_id: string; handle: string; name: string; median_views: number; shorts: number; last_scan: string }[];
  watched: { handle: string; name: string }[];
  lessons: string[];
  email_ready: boolean;
  youtube_ready: boolean;
};

export const BUSY: ItemStatus[] = ["making", "revising", "scheduling"];

export async function api<T>(path: string, body?: unknown): Promise<T> {
  const res = await fetch(`/api/backend/autopilot${path}`, {
    method: body === undefined ? "GET" : "POST",
    headers: body === undefined ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
    cache: "no-store",
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error((data as { detail?: string }).detail || `Request failed (${res.status})`);
  return data as T;
}

export function watTime(iso: string | null | undefined): string {
  if (!iso) return "";
  const d = new Date(iso);
  // WAT is UTC+1 all year.
  const wat = new Date(d.getTime() + 60 * 60 * 1000);
  const day = wat.toLocaleDateString("en-GB", { weekday: "short", day: "numeric", month: "short", timeZone: "UTC" });
  const time = wat.toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit", timeZone: "UTC" });
  return `${day}, ${time} WAT`;
}

export function mmss(seconds?: number): string {
  if (seconds === undefined || seconds === null) return "";
  const s = Math.max(0, Math.round(seconds));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const r = String(s % 60).padStart(2, "0");
  return h ? `${h}:${String(m).padStart(2, "0")}:${r}` : `${m}:${r}`;
}
