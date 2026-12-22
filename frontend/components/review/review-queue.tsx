"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { AlertCircle, CalendarClock, ChevronDown, Loader2, Pause, Play, Radar, Zap } from "lucide-react";

import type { Item, Overview } from "./types";
import { BUSY, api, watTime } from "./types";
import { AppHeader, FootageLine, ProofLine, StatusChip } from "./ui";

export function ReviewQueue() {
  const [items, setItems] = useState<Item[] | null>(null);
  const [overview, setOverview] = useState<Overview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [showLog, setShowLog] = useState(false);
  const [showDone, setShowDone] = useState(false);

  const load = useCallback(async () => {
    try {
      const [list, ov] = await Promise.all([api<Item[]>("/items"), api<Overview>("/overview")]);
      setItems(list);
      setOverview(ov);
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  const working = !!overview?.run.running || !!items?.some((i) => BUSY.includes(i.status));
  useEffect(() => {
    const t = setInterval(load, working ? 4000 : 30000);
    return () => clearInterval(t);
  }, [load, working]);

  const act = async (fn: () => Promise<unknown>) => {
    setBusy(true);
    try {
      await fn();
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  const waiting = items?.filter((i) => ["review", "revising", "scheduling", "making"].includes(i.status)) ?? [];
  const scheduled = items?.filter((i) => i.status === "scheduled" || i.status === "approved") ?? [];
  const done = items?.filter((i) => ["rejected", "failed"].includes(i.status)) ?? [];

  return (
    <div className="min-h-screen bg-[#09090b] text-zinc-100 antialiased">
      <AppHeader active="review" />
      <main className="mx-auto max-w-6xl space-y-8 px-4 py-8 sm:px-6">
        {error && (
          <div className="flex items-start gap-2 rounded-xl border border-red-500/30 bg-red-500/10 p-3 text-sm text-red-200">
            <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" /> {error}
          </div>
        )}

        {/* Autopilot */}
        <section className="rounded-2xl border border-zinc-800 bg-[#121217] p-5 shadow-xl">
          <div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
            <div className="flex items-start gap-3">
              <span className="mt-0.5 flex h-9 w-9 items-center justify-center rounded-xl bg-orange-500/10">
                <Radar className="h-5 w-5 text-[#FF6B00]" />
              </span>
              <div>
                <h1 className="text-base font-bold text-white">Autopilot</h1>
                {!overview ? (
                  <p className="text-xs text-zinc-500">Loading…</p>
                ) : overview.run.running ? (
                  <p className="flex items-center gap-1.5 text-xs text-sky-300">
                    <Loader2 className="h-3.5 w-3.5 animate-spin" /> Working now: researching and making today&apos;s Shorts.
                  </p>
                ) : overview.paused || !overview.enabled ? (
                  <p className="text-xs text-zinc-400">Paused. Nothing runs until you resume.</p>
                ) : (
                  <p className="text-xs text-zinc-400">
                    Next run <span className="font-semibold text-zinc-200">{watTime(overview.next_run_at)}</span>: finds{" "}
                    {overview.per_day} proven Shorts, remakes them and emails you to approve.
                  </p>
                )}
                {overview && (
                  <p className="mt-1 text-[11px] text-zinc-500">
                    Watching {overview.watched.map((c) => c.name).join(", ")} ·{" "}
                    {overview.pool.toLocaleString()} proven Shorts left to use · posts go out at{" "}
                    {overview.post_slots.split(",").join(" and ")} WAT
                    {!overview.email_ready && <span className="text-red-300"> · email is not set up</span>}
                  </p>
                )}
              </div>
            </div>
            <div className="flex items-center gap-2">
              <button
                disabled={busy || !overview || overview.run.running}
                onClick={() => act(() => api("/run", {}))}
                className="inline-flex items-center gap-1.5 rounded-xl bg-[#FF6B00] px-3.5 py-2 text-xs font-bold text-white hover:bg-orange-500 disabled:opacity-40"
              >
                <Zap className="h-3.5 w-3.5" /> Run now
              </button>
              {overview && (
                <button
                  disabled={busy}
                  onClick={() => act(() => api("/pause", { paused: !overview.paused }))}
                  className="inline-flex items-center gap-1.5 rounded-xl border border-zinc-700 bg-zinc-900 px-3.5 py-2 text-xs font-semibold text-zinc-200 hover:bg-zinc-800 disabled:opacity-40"
                >
                  {overview.paused ? <Play className="h-3.5 w-3.5" /> : <Pause className="h-3.5 w-3.5" />}
                  {overview.paused ? "Resume" : "Pause"}
                </button>
              )}
            </div>
          </div>
          {overview?.run.log && overview.run.log.length > 0 && (
            <div className="mt-4 border-t border-zinc-800 pt-3">
              <button onClick={() => setShowLog(!showLog)} className="flex items-center gap-1 text-[11px] font-semibold text-zinc-400 hover:text-white">
                <ChevronDown className={`h-3.5 w-3.5 transition-transform ${showLog ? "rotate-180" : ""}`} />
                {overview.run.running ? "What it's doing" : `Last run${overview.run.finished_at ? `, finished ${watTime(overview.run.finished_at)}` : ""}`}
              </button>
              {showLog && (
                <pre className="mt-2 max-h-64 overflow-auto rounded-lg bg-black/60 p-3 font-mono text-[11px] leading-relaxed text-zinc-400">
                  {overview.run.log.join("\n")}
                </pre>
              )}
            </div>
          )}
        </section>

        {/* Waiting */}
        <section className="space-y-3">
          <h2 className="text-sm font-bold text-white">Waiting for you {waiting.length > 0 && <span className="text-zinc-500">({waiting.length})</span>}</h2>
          {items === null ? (
            <p className="text-xs text-zinc-500">Loading…</p>
          ) : waiting.length === 0 ? (
            <p className="rounded-xl border border-dashed border-zinc-800 p-6 text-center text-xs text-zinc-500">
              Nothing to review. The next batch arrives with the next run, or press Run now.
            </p>
          ) : (
            <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
              {waiting.map((i) => (
                <ItemCard key={i.id} item={i} />
              ))}
            </div>
          )}
        </section>

        {scheduled.length > 0 && (
          <section className="space-y-3">
            <h2 className="flex items-center gap-1.5 text-sm font-bold text-white">
              <CalendarClock className="h-4 w-4 text-emerald-400" /> Scheduled
            </h2>
            <div className="divide-y divide-zinc-800 rounded-xl border border-zinc-800 bg-[#121217]">
              {scheduled.map((i) => (
                <Link key={i.id} href={`/review/${i.id}`} className="flex items-center justify-between gap-3 px-4 py-3 hover:bg-zinc-900/60">
                  <span className="truncate text-xs font-semibold text-zinc-200">{i.meta?.title || i.hook_title}</span>
                  {i.status === "approved" ? (
                    <span className="shrink-0 text-[11px] text-amber-300">Approved, goes to Postiz when it&apos;s back up</span>
                  ) : (
                    <span className="shrink-0 text-[11px] text-emerald-300">{i.scheduled_human || watTime(i.scheduled_at)}</span>
                  )}
                </Link>
              ))}
            </div>
          </section>
        )}

        {done.length > 0 && (
          <section className="space-y-3">
            <button onClick={() => setShowDone(!showDone)} className="flex items-center gap-1 text-sm font-bold text-zinc-400 hover:text-white">
              <ChevronDown className={`h-4 w-4 transition-transform ${showDone ? "rotate-180" : ""}`} /> Rejected and failed ({done.length})
            </button>
            {showDone && (
              <div className="divide-y divide-zinc-800 rounded-xl border border-zinc-800 bg-[#121217]">
                {done.map((i) => (
                  <Link key={i.id} href={`/review/${i.id}`} className="flex items-center justify-between gap-3 px-4 py-3 hover:bg-zinc-900/60">
                    <span className="truncate text-xs text-zinc-300">{i.hook_title || i.source_title}</span>
                    <span className="shrink-0 truncate text-[11px] text-zinc-500 max-w-[45%]">
                      {i.status === "failed" ? i.error : i.feedback.at(-1)?.text || "Rejected"}
                    </span>
                  </Link>
                ))}
              </div>
            )}
          </section>
        )}

        {overview && overview.lessons.length > 0 && (
          <section className="rounded-xl border border-zinc-800 bg-[#121217] p-4">
            <h2 className="text-xs font-bold text-white">What the picker has learned from you</h2>
            <ul className="mt-2 space-y-1 text-[11px] text-zinc-400">
              {overview.lessons.map((l, n) => (
                <li key={n}>· {l}</li>
              ))}
            </ul>
          </section>
        )}
      </main>
    </div>
  );
}

function ItemCard({ item }: { item: Item }) {
  return (
    <Link
      href={`/review/${item.id}`}
      className="group flex flex-col overflow-hidden rounded-2xl border border-zinc-800 bg-[#121217] shadow-lg transition-colors hover:border-orange-500/40"
    >
      <div className="aspect-[9/16] max-h-80 w-full bg-black">
        {item.video_url ? (
          <video src={`${item.video_url}#t=1.5`} preload="metadata" muted playsInline className="h-full w-full object-contain" />
        ) : (
          <div className="flex h-full items-center justify-center text-xs text-zinc-500">
            {BUSY.includes(item.status) ? <Loader2 className="h-5 w-5 animate-spin" /> : "No video"}
          </div>
        )}
      </div>
      <div className="space-y-1.5 p-4">
        <StatusChip status={item.status} />
        <p className="text-sm font-extrabold leading-snug text-white group-hover:text-orange-200">{item.hook_title || item.source_title}</p>
        <ProofLine item={item} />
        <FootageLine item={item} />
      </div>
    </Link>
  );
}
