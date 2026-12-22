"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import {
  AlertCircle,
  ArrowLeft,
  CalendarCheck,
  CheckCircle2,
  ChevronDown,
  ExternalLink,
  Loader2,
  MessageSquareText,
  ThumbsDown,
} from "lucide-react";

import type { Item } from "./types";
import { BUSY, api, mmss } from "./types";
import { AppHeader, FootageLine, ProofLine, StatusChip } from "./ui";

type Panel = null | "change" | "reject";

export function ReviewItem({ id }: { id: string }) {
  const [item, setItem] = useState<Item | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [sending, setSending] = useState(false);
  const [panel, setPanel] = useState<Panel>(null);
  const [text, setText] = useState("");
  const [showLog, setShowLog] = useState(false);
  const [form, setForm] = useState({ title: "", synopsis: "", hashtags: "", tags: "" });
  const [dirty, setDirty] = useState(false);

  const load = useCallback(async () => {
    try {
      const data = await api<Item>(`/items/${id}`);
      setItem(data);
      setError(null);
      if (!dirty && data.meta) {
        setForm({
          title: data.meta.title,
          synopsis: data.meta.synopsis,
          hashtags: data.meta.hashtags.join(" "),
          tags: data.meta.tags.join(", "),
        });
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }, [id, dirty]);

  useEffect(() => {
    load();
  }, [load]);

  const working = !!item && BUSY.includes(item.status);
  useEffect(() => {
    if (!working) return;
    const t = setInterval(load, 3000);
    return () => clearInterval(t);
  }, [load, working]);

  const edit = (key: keyof typeof form) => (e: React.ChangeEvent<HTMLInputElement | HTMLTextAreaElement>) => {
    setForm({ ...form, [key]: e.target.value });
    setDirty(true);
  };

  const send = async (path: string, body: unknown) => {
    setSending(true);
    setError(null);
    try {
      await api(path, body);
      setPanel(null);
      setText("");
      setDirty(false);
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setSending(false);
    }
  };

  const approve = () =>
    send(`/items/${id}/approve`, {
      title: form.title,
      synopsis: form.synopsis,
      hashtags: form.hashtags.split(/\s+/).filter(Boolean),
      tags: form.tags.split(",").map((t) => t.trim()).filter(Boolean),
    });

  const originalLink =
    item?.original && `https://www.youtube.com/watch?v=${item.original.video_id}&t=${Math.floor(item.clip_start ?? item.original.start)}s`;

  return (
    <div className="min-h-screen bg-[#09090b] text-zinc-100 antialiased">
      <AppHeader active="review" />
      <main className="mx-auto max-w-6xl px-4 py-6 sm:px-6">
        <Link href="/review" className="mb-4 inline-flex items-center gap-1 text-xs font-semibold text-zinc-400 hover:text-white">
          <ArrowLeft className="h-3.5 w-3.5" /> Review queue
        </Link>

        {error && (
          <div className="mb-4 flex items-start gap-2 rounded-xl border border-red-500/30 bg-red-500/10 p-3 text-sm text-red-200">
            <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" /> {error}
          </div>
        )}

        {!item ? (
          !error && <p className="text-xs text-zinc-500">Loading…</p>
        ) : (
          <div className="grid items-start gap-6 lg:grid-cols-[minmax(0,380px)_1fr]">
            {/* Video */}
            <div className="overflow-hidden rounded-2xl border border-zinc-800 bg-black shadow-xl">
              {item.video_url && !["making"].includes(item.status) ? (
                <video key={item.video_url} src={item.video_url} controls playsInline preload="auto" className="aspect-[9/16] w-full bg-black" />
              ) : (
                <div className="flex aspect-[9/16] w-full items-center justify-center text-xs text-zinc-500">
                  {working ? <Loader2 className="h-6 w-6 animate-spin" /> : "No video"}
                </div>
              )}
            </div>

            {/* Details and decisions */}
            <div className="space-y-5">
              <div className="space-y-2">
                <div className="flex flex-wrap items-center gap-2">
                  <StatusChip status={item.status} />
                  {item.status === "scheduled" && (
                    <span className="text-xs text-emerald-300">Goes out {item.scheduled_human}</span>
                  )}
                </div>
                <h1 className="text-xl font-extrabold tracking-tight text-white">{item.hook_title || item.source_title}</h1>
                <ProofLine item={item} />
                <FootageLine item={item} />
                <div className="flex flex-wrap gap-3 pt-1 text-[11px]">
                  <a href={item.source_url} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 text-zinc-400 hover:text-white">
                    Their Short <ExternalLink className="h-3 w-3" />
                  </a>
                  {originalLink && (
                    <a href={originalLink} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 text-zinc-400 hover:text-white">
                      Original at {mmss(item.clip_start)} <ExternalLink className="h-3 w-3" />
                    </a>
                  )}
                  {item.postiz_preview_url && (
                    <a href={item.postiz_preview_url} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 text-emerald-300 hover:text-emerald-200">
                      Open in Postiz <ExternalLink className="h-3 w-3" />
                    </a>
                  )}
                </div>
                {item.why && <p className="text-[11px] italic text-zinc-500">Why it was picked: {item.why}</p>}
              </div>

              {item.error && item.status !== "approved" && (
                <div className="flex items-start gap-2 rounded-xl border border-red-500/30 bg-red-500/10 p-3 text-xs text-red-200">
                  <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" /> {item.error}
                </div>
              )}

              {working && (
                <div className="flex items-center gap-2 rounded-xl border border-sky-500/20 bg-sky-500/5 p-3 text-xs text-sky-200">
                  <Loader2 className="h-4 w-4 animate-spin" />
                  {item.status === "revising" ? "Making your change. You'll get an email when it's ready." :
                    item.status === "scheduling" ? "Uploading to Postiz…" : "Being made…"}{" "}
                  {item.log?.at(-1)?.replace(/^\[[^\]]+\]\s*/, "")}
                </div>
              )}

              {item.meta && (
                <div className="space-y-3 rounded-2xl border border-zinc-800 bg-[#121217] p-4">
                  <Field label="YouTube title">
                    <input value={form.title} onChange={edit("title")} disabled={item.status !== "review"} className={inputCls} />
                  </Field>
                  <Field label="Description">
                    <textarea value={form.synopsis} onChange={edit("synopsis")} rows={4} disabled={item.status !== "review"} className={inputCls} />
                  </Field>
                  <div className="grid gap-3 sm:grid-cols-2">
                    <Field label="Hashtags">
                      <input value={form.hashtags} onChange={edit("hashtags")} disabled={item.status !== "review"} className={inputCls} />
                    </Field>
                    <Field label="Search tags (comma separated)">
                      <input value={form.tags} onChange={edit("tags")} disabled={item.status !== "review"} className={inputCls} />
                    </Field>
                  </div>
                  <p className="text-[11px] text-zinc-500">Our channel line (Subscribe @startupsdaily) is added under the description.</p>
                </div>
              )}

              {item.status === "review" && (
                <div className="space-y-3">
                  <div className="flex flex-wrap gap-2">
                    <button onClick={approve} disabled={sending} className="inline-flex items-center gap-1.5 rounded-xl bg-[#FF6B00] px-4 py-2.5 text-sm font-bold text-white hover:bg-orange-500 disabled:opacity-40">
                      {sending ? <Loader2 className="h-4 w-4 animate-spin" /> : <CalendarCheck className="h-4 w-4" />}
                      Approve for {item.next_slot_human}
                    </button>
                    <button onClick={() => setPanel(panel === "change" ? null : "change")} className={ghostCls(panel === "change")}>
                      <MessageSquareText className="h-4 w-4" /> Ask for a change
                    </button>
                    <button onClick={() => setPanel(panel === "reject" ? null : "reject")} className={ghostCls(panel === "reject")}>
                      <ThumbsDown className="h-4 w-4" /> Reject
                    </button>
                  </div>

                  {panel && (
                    <div className="space-y-2 rounded-2xl border border-zinc-800 bg-[#121217] p-4">
                      <p className="text-xs text-zinc-400">
                        {panel === "change"
                          ? "Say it plainly, e.g. “start when he says the word Amazon”, “cut the last 5 seconds”, “banner: BEZOS ON WHY CUSTOMERS COME FIRST”, “no logo”."
                          : "Why not? The picker reads this and avoids the same kind of clip."}
                      </p>
                      <textarea value={text} onChange={(e) => setText(e.target.value)} rows={3} autoFocus className={inputCls} />
                      <button
                        disabled={sending || (panel === "change" && text.trim().length < 3)}
                        onClick={() =>
                          panel === "change"
                            ? send(`/items/${id}/revise`, { request: text })
                            : send(`/items/${id}/reject`, { reason: text })
                        }
                        className="inline-flex items-center gap-1.5 rounded-xl bg-zinc-100 px-4 py-2 text-xs font-bold text-zinc-900 hover:bg-white disabled:opacity-40"
                      >
                        {sending && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
                        {panel === "change" ? "Make this change" : "Reject this Short"}
                      </button>
                    </div>
                  )}
                </div>
              )}

              {item.status === "approved" && (
                <div className="flex items-center gap-2 rounded-xl border border-amber-500/20 bg-amber-500/5 p-3 text-xs text-amber-200">
                  <CheckCircle2 className="h-4 w-4" /> Approved. Nothing more to do: it goes to Postiz on its own as soon as Postiz answers.
                </div>
              )}

              {item.status === "scheduled" && (
                <div className="flex items-center gap-2 rounded-xl border border-emerald-500/20 bg-emerald-500/5 p-3 text-xs text-emerald-200">
                  <CheckCircle2 className="h-4 w-4" /> Approved. Postiz posts it to YouTube {item.scheduled_human}.
                </div>
              )}

              {item.feedback.length > 0 && (
                <div className="space-y-2">
                  <h2 className="text-xs font-bold text-white">History</h2>
                  {item.feedback.map((f, n) => (
                    <div key={n} className="rounded-xl border border-zinc-800 bg-[#121217] p-3 text-xs">
                      <p className="font-semibold text-zinc-200">
                        {f.kind === "changes" ? "You asked:" : f.kind === "reject" ? "Rejected:" : "Approved"} {f.text && `“${f.text}”`}
                      </p>
                      {f.result && <p className="mt-1 text-zinc-400">{f.result}</p>}
                    </div>
                  ))}
                </div>
              )}

              {item.log && item.log.length > 0 && (
                <div>
                  <button onClick={() => setShowLog(!showLog)} className="flex items-center gap-1 text-[11px] font-semibold text-zinc-500 hover:text-white">
                    <ChevronDown className={`h-3.5 w-3.5 transition-transform ${showLog ? "rotate-180" : ""}`} /> How it was made
                  </button>
                  {showLog && (
                    <pre className="mt-2 max-h-72 overflow-auto rounded-lg bg-black/60 p-3 font-mono text-[11px] leading-relaxed text-zinc-400">
                      {item.log.join("\n")}
                    </pre>
                  )}
                </div>
              )}
            </div>
          </div>
        )}
      </main>
    </div>
  );
}

const inputCls =
  "block w-full rounded-xl border border-zinc-700 bg-zinc-900/90 px-3 py-2 text-sm text-white placeholder-zinc-500 focus:border-[#FF6B00] focus:outline-none focus:ring-1 focus:ring-[#FF6B00] disabled:opacity-60";

const ghostCls = (on: boolean) =>
  `inline-flex items-center gap-1.5 rounded-xl border px-4 py-2.5 text-sm font-semibold transition-colors ${
    on ? "border-zinc-500 bg-zinc-800 text-white" : "border-zinc-700 bg-zinc-900 text-zinc-200 hover:bg-zinc-800"
  }`;

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <label className="block space-y-1">
      <span className="text-[11px] font-semibold text-zinc-400">{label}</span>
      {children}
    </label>
  );
}
