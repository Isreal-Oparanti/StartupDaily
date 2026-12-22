import Link from "next/link";
import { Video } from "lucide-react";

import type { Item, ItemStatus } from "./types";
import { mmss } from "./types";

export function AppHeader({ active }: { active: "studio" | "review" }) {
  const tab = (href: string, label: string, on: boolean) => (
    <Link
      href={href}
      className={`rounded-lg px-3 py-1.5 text-xs font-semibold transition-colors ${
        on ? "bg-zinc-800 text-white" : "text-zinc-400 hover:text-white"
      }`}
    >
      {label}
    </Link>
  );
  return (
    <header className="sticky top-0 z-50 border-b border-zinc-800/80 bg-[#0c0c10]/90 backdrop-blur-md">
      <div className="mx-auto flex max-w-6xl items-center justify-between px-4 py-3 sm:px-6">
        <div className="flex items-center gap-2.5">
          <span className="flex h-8 w-8 items-center justify-center rounded-lg bg-[#FF6B00] shadow-md shadow-orange-500/20">
            <Video className="h-4 w-4 text-white" />
          </span>
          <span className="text-sm font-bold tracking-tight text-white">Startup Daily Studio</span>
        </div>
        <nav className="flex items-center gap-1">
          {tab("/review", "Review queue", active === "review")}
          {tab("/", "Make one by hand", active === "studio")}
        </nav>
      </div>
    </header>
  );
}

const STATUS: Record<ItemStatus, { label: string; cls: string }> = {
  making: { label: "Being made", cls: "bg-sky-500/10 text-sky-300 border-sky-500/20" },
  review: { label: "Waiting for you", cls: "bg-orange-500/10 text-orange-300 border-orange-500/30" },
  revising: { label: "Making your change", cls: "bg-sky-500/10 text-sky-300 border-sky-500/20" },
  scheduling: { label: "Sending to Postiz", cls: "bg-sky-500/10 text-sky-300 border-sky-500/20" },
  approved: { label: "Approved · waiting for Postiz", cls: "bg-amber-500/10 text-amber-300 border-amber-500/20" },
  scheduled: { label: "Scheduled", cls: "bg-emerald-500/10 text-emerald-300 border-emerald-500/20" },
  rejected: { label: "Rejected", cls: "bg-zinc-800 text-zinc-400 border-zinc-700" },
  failed: { label: "Failed", cls: "bg-red-500/10 text-red-300 border-red-500/20" },
};

export function StatusChip({ status }: { status: ItemStatus }) {
  const s = STATUS[status] ?? STATUS.failed;
  return (
    <span className={`inline-flex items-center rounded-full border px-2.5 py-0.5 text-[11px] font-semibold ${s.cls}`}>
      {s.label}
    </span>
  );
}

export function ProofLine({ item }: { item: Item }) {
  return (
    <p className="text-xs text-zinc-400">
      {item.source_channel}&apos;s Short of this moment:{" "}
      <span className="font-semibold text-zinc-200">{item.source_views.toLocaleString()} views</span>,{" "}
      {Math.round(item.source_outlier).toLocaleString()}× their usual.
    </p>
  );
}

export function FootageLine({ item }: { item: Item }) {
  if (item.mode === "original" && item.original) {
    return (
      <p className="text-xs text-zinc-400">
        <span className="font-semibold text-emerald-300">Cut fresh from the full original</span> (
        {item.original.channel}, {mmss(item.clip_start)}–{mmss(item.clip_end)}
        {item.clip_height ? `, ${item.clip_height}p` : ""}).
      </p>
    );
  }
  if (item.mode === "refurbish") {
    return (
      <p className="text-xs text-zinc-400">
        <span className="font-semibold text-zinc-200">Cleaned-up copy of the Short</span>
        {item.original_unavailable ? " (the original was found but wouldn't download)" : " (the full original wasn't found)"}.
      </p>
    );
  }
  return null;
}
