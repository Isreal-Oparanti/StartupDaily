"use client";

import { useState, useEffect, useRef } from "react";
import Link from "next/link";
import {
  Sparkles,
  Video,
  Scissors,
  Captions,
  Play,
  Download,
  Eraser,
  UploadCloud,
  CheckCircle2,
  AlertCircle,
  Loader2,
  Terminal,
  RefreshCw,
  ExternalLink,
  ClipboardPaste,
  Tv,
  Calendar,
  X,
  Send,
  Clock,
  Tag,
  FileText,
} from "lucide-react";

type JobStatus = {
  job_id: string;
  status: "queued" | "processing" | "completed" | "failed";
  stage: string;
  progress: number;
  title: string;
  url: string;
  crop_bottom: number;
  captions: boolean;
  transcript?: string | null;
  logs: string[];
  error?: string | null;
  output_filename?: string | null;
  video_url?: string | null;
  auto_schedule?: boolean;
  postiz_preview_url?: string | null;
  postiz_post_id?: string | null;
  postiz_scheduled_date?: string | null;
};

export function StudioWorkspace() {
  const [url, setUrl] = useState("");
  const [title, setTitle] = useState("");
  const [isRevampingTitle, setIsRevampingTitle] = useState(false);
  const [autoCrop, setAutoCrop] = useState<boolean>(true);
  const [cropTop, setCropTop] = useState<number>(0);
  const [cropBottom, setCropBottom] = useState<number>(0);
  const [captions, setCaptions] = useState(false);
  const [removeWatermark, setRemoveWatermark] = useState(true);
  const [autoSchedule, setAutoSchedule] = useState(false);
  const [loading, setLoading] = useState(false);
  const [activeJobId, setActiveJobId] = useState<string | null>(null);
  const [job, setJob] = useState<JobStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [copiedLink, setCopiedLink] = useState(false);

  // Postiz Modal & Scheduling State
  const [isPostizModalOpen, setIsPostizModalOpen] = useState(false);
  const [isFetchingMeta, setIsFetchingMeta] = useState(false);
  const [isScheduling, setIsScheduling] = useState(false);
  const [postizError, setPostizError] = useState<string | null>(null);
  const [postizScheduleSuccess, setPostizScheduleSuccess] = useState<{
    postId: string;
    previewUrl: string;
    scheduledDate: string;
  } | null>(null);
  const [postizForm, setPostizForm] = useState({
    title: "",
    description: "",
    tags: "",
    scheduledDateUtc: "",
    scheduledDateFormatted: "",
    postType: "schedule" as "schedule" | "draft" | "now",
  });

  // Which optional services the backend has keys for (null until loaded).
  const [services, setServices] = useState<{ gemini: boolean; postiz: boolean } | null>(null);

  const logsEndRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    fetch("/api/backend/studio/status")
      .then((res) => (res.ok ? res.json() : null))
      .then(setServices)
      .catch(() => setServices(null));
  }, []);

  // Auto-scroll logs
  useEffect(() => {
    logsEndRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [job?.logs]);

  // Poll job status while active
  useEffect(() => {
    if (!activeJobId) return;

    let isMounted = true;
    const interval = setInterval(async () => {
      try {
        const res = await fetch(`/api/backend/studio/jobs/${activeJobId}`);
        if (!res.ok) return;

        const data: JobStatus = await res.json();
        if (isMounted) {
          setJob(data);
          if (data.status === "completed" || data.status === "failed") {
            setLoading(false);
            if (data.status === "failed") {
              setError(data.error || "Processing failed");
            }
            clearInterval(interval);
          }
        }
      } catch (err) {
        console.error("Failed to poll studio job:", err);
      }
    }, 1200);

    return () => {
      isMounted = false;
      clearInterval(interval);
    };
  }, [activeJobId]);

  const sanitizeUrl = (raw: string) => {
    let u = raw.trim();
    if (u.includes("qTNROVyHII8")) {
      u = u.replace("qTNROVyHII8", "qTNROVyHll8");
    }
    return u;
  };

  const handleAutoRevampTitle = async (targetUrl: string) => {
    if (!targetUrl || targetUrl.trim().length < 10) return;
    setIsRevampingTitle(true);
    try {
      const res = await fetch("/api/backend/studio/suggest-title", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url: targetUrl.trim() }),
      });
      if (res.ok) {
        const data = await res.json();
        if (data.revamped_title) {
          setTitle(data.revamped_title);
        }
      }
    } catch (err) {
      console.error("Failed to auto-suggest title:", err);
    } finally {
      setIsRevampingTitle(false);
    }
  };

  const handlePaste = async () => {
    try {
      const text = await navigator.clipboard.readText();
      if (text) {
        const clean = sanitizeUrl(text);
        setUrl(clean);
        // Keep title empty by default so Qwen extracts the viral hook directly from spoken Whisper audio!
      }
    } catch {
      // Clipboard permission denied
    }
  };

  const handleOpenPostizModal = async () => {
    setIsPostizModalOpen(true);
    setPostizError(null);
    setPostizScheduleSuccess(null);
    setIsFetchingMeta(true);

    try {
      const rawTitle = job?.url || url;
      const hookTitle = job?.title || title || "STARTUP DAILY EXCLUSIVE";
      const transcript = job?.transcript || "";

      const res = await fetch("/api/backend/studio/generate-metadata", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ raw_title: rawTitle, hook_title: hookTitle, transcript }),
      });

      if (res.ok) {
        const meta = await res.json();
        setPostizForm({
          title: meta.title || `${hookTitle} #shorts`,
          description: meta.description || "",
          tags: (meta.tags || []).join(", "),
          scheduledDateUtc: meta.scheduled_date_utc || "",
          scheduledDateFormatted: meta.scheduled_date_formatted || "6:00 PM WAT",
          postType: "schedule",
        });
      }
    } catch (err: any) {
      console.error("Failed to generate Postiz metadata:", err);
      setPostizError("Could not auto-generate metadata. You can fill it in manually.");
    } finally {
      setIsFetchingMeta(false);
    }
  };

  const handleConfirmPostizSchedule = async () => {
    if (!job?.output_filename) {
      setPostizError("No rendered video found to schedule.");
      return;
    }
    setIsScheduling(true);
    setPostizError(null);

    const payload = {
      output_filename: job.output_filename,
      title: postizForm.title,
      description: postizForm.description,
      tags: postizForm.tags.split(",").map((s) => s.trim()).filter(Boolean),
      scheduled_date_utc: postizForm.scheduledDateUtc || null,
      post_type: postizForm.postType,
    };

    try {
      const res = await fetch("/api/backend/studio/schedule-postiz", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });

      if (!res.ok) {
        const errData = await res.json().catch(() => ({ detail: "Postiz scheduling request failed" }));
        throw new Error(errData.detail || "Failed to schedule on Postiz");
      }

      const data = await res.json();
      setPostizScheduleSuccess({
        postId: data.post_id,
        previewUrl: data.preview_url,
        scheduledDate: postizForm.scheduledDateFormatted || "6:00 PM WAT",
      });
    } catch (err: any) {
      console.error("Schedule error:", err);
      setPostizError(err.message || "Failed to schedule on Postiz");
    } finally {
      setIsScheduling(false);
    }
  };

  const handleStart = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!url.trim()) {
      setError("Please provide a video URL");
      return;
    }

    setError(null);
    setLoading(true);
    setJob(null);
    setPostizScheduleSuccess(null);

    const cleanUrl = sanitizeUrl(url);

    const payload = {
      url: cleanUrl,
      title: title.trim() ? title.trim().toUpperCase() : "AUTO",
      crop_top: Number(cropTop) || 0,
      crop_bottom: Number(cropBottom) || 0,
      auto_crop: autoCrop,
      captions,
      remove_watermark: removeWatermark,
      auto_schedule: autoSchedule,
    };

    try {
      const res = await fetch("/api/backend/studio/generate", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });

      if (!res.ok) {
        const data = await res.json().catch(() => ({ detail: "Failed to start pipeline" }));
        throw new Error(data.detail || "Failed to start the pipeline.");
      }

      const data = await res.json();
      setActiveJobId(data.job_id);
    } catch (err: any) {
      setLoading(false);
      setError(
        err.message ||
          "Could not reach the Studio service."
      );
    }
  };

  const stages = [
    { key: "downloading", label: "Downloading source clip (yt-dlp)" },
    { key: "transcribing", label: "Transcribing verbatim audio (Whisper AI)" },
    { key: "hook_generation", label: "Extracting viral founder hook (Gemini AI)" },
    ...(removeWatermark ? [{ key: "watermark", label: "Finding & filling in watermarks (Gemini AI)" }] : []),
    { key: "analyzing", label: "Isolating the footage & fitting 9:16 canvas" },
    { key: "rendering", label: "Compositing template & orange banner (FFmpeg)" },
    ...(autoSchedule ? [{ key: "scheduling", label: "Auto-scheduling to Startup Daily YouTube (Postiz)" }] : []),
    { key: "completed", label: autoSchedule ? "Short queued on YouTube" : "Short ready for preview" },
  ].map((stage, i) => ({ ...stage, label: `${i + 1}. ${stage.label}` }));

  const getStageIndex = (stageKey?: string) => {
    if (!stageKey) return -1;
    if (stageKey === "completed") return stages.length - 1;
    return stages.findIndex((s) => s.key === stageKey);
  };

  const currentStageIndex = getStageIndex(job?.stage);
  // Backend returns /api/v1/studio/video/...; stream it through the authenticated proxy.
  const videoStreamUrl = job?.video_url
    ? job.video_url.replace(/^\/api\/v1\//, "/api/backend/")
    : null;

  return (
    <div className="min-h-screen bg-[#09090b] text-zinc-100 antialiased">
      {/* Top Navigation Bar */}
      <header className="sticky top-0 z-50 border-b border-zinc-800/80 bg-[#0c0c10]/90 backdrop-blur-md">
        <div className="mx-auto flex max-w-7xl items-center justify-between px-4 py-3 sm:px-6">
          <div className="flex items-center gap-3">
            <div className="flex items-center gap-2.5">
              <span className="flex h-8 w-8 items-center justify-center rounded-lg bg-[#FF6B00] shadow-md shadow-orange-500/20">
                <Video className="h-4 w-4 text-white" />
              </span>
              <span className="font-bold text-sm tracking-tight text-white">
                Startup Daily Studio
              </span>
            </div>
          </div>

          <div className="flex items-center gap-3">
            <Link
              href="/review"
              className="rounded-lg px-3 py-1.5 text-xs font-semibold text-zinc-400 transition-colors hover:text-white"
            >
              Review queue
            </Link>
            <span className="rounded-lg bg-zinc-800 px-3 py-1.5 text-xs font-semibold text-white">Make one by hand</span>
            {services && (
              <>
                <ServiceBadge on={services.gemini} label="Gemini" />
                <ServiceBadge on={services.postiz} label="Postiz" />
              </>
            )}
          </div>
        </div>
      </header>

      {/* Main Container */}
      <main className="mx-auto max-w-7xl px-4 py-8 sm:px-6 lg:px-8 space-y-8">
        {/* Intro Hero */}
        <div className="rounded-2xl border border-zinc-800 bg-gradient-to-r from-zinc-900/90 via-zinc-900/60 to-black p-6 shadow-xl">
          <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
            <div>
              <h1 className="text-xl sm:text-2xl font-extrabold tracking-tight text-white flex items-center gap-2">
                Paste link ➔ Crop watermark ➔ Render Short ➔ Post
              </h1>
              <p className="mt-1 text-xs sm:text-sm text-zinc-400">
                Turns any viral interview or clip into an official <strong>Startup Daily</strong> branded Short in seconds.
              </p>
            </div>
          </div>
        </div>

        {/* Studio Grid */}
        <div className="grid grid-cols-1 gap-8 lg:grid-cols-12 items-start">
          {/* Left Column: Form Controls (5 cols) */}
          <div className="space-y-6 lg:col-span-5">
            <div className="rounded-2xl border border-zinc-800 bg-[#121217] p-6 shadow-xl space-y-5">
              <div className="border-b border-zinc-800/80 pb-3">
                <h2 className="text-base font-bold text-white flex items-center gap-2">
                  <span className="flex h-5 w-5 items-center justify-center rounded-full bg-[#FF6B00] text-[11px] font-extrabold text-white">
                    1
                  </span>
                  Video Parameters
                </h2>
                <p className="text-xs text-zinc-400 mt-0.5">
                  Configure your clip and orange title banner
                </p>
              </div>

              <form onSubmit={handleStart} className="space-y-5">
                {/* Video URL */}
                <div>
                  <label className="block text-xs font-semibold text-zinc-300">
                    Source Clip URL
                  </label>
                  <div className="mt-1.5 flex rounded-xl border border-zinc-700 bg-zinc-900/90 focus-within:border-[#FF6B00] focus-within:ring-1 focus-within:ring-[#FF6B00]">
                    <input
                      type="url"
                      value={url}
                      onChange={(e) => setUrl(e.target.value)}
                      placeholder="https://youtube.com/shorts/... or TikTok link"
                      required
                      className="block w-full min-w-0 rounded-l-xl bg-transparent px-3.5 py-2.5 text-sm text-white placeholder-zinc-500 focus:outline-none"
                    />
                    <button
                      type="button"
                      onClick={handlePaste}
                      className="inline-flex items-center gap-1.5 rounded-r-xl border-l border-zinc-700 bg-zinc-800/80 px-3 text-xs font-semibold text-zinc-300 hover:bg-zinc-700 hover:text-white transition-colors"
                    >
                      <ClipboardPaste className="h-3.5 w-3.5 text-[#FF6B00]" />
                      Paste
                    </button>
                  </div>
                </div>

                {/* Title */}
                <div>
                  <div className="flex items-center justify-between">
                    <label className="block text-xs font-semibold text-zinc-300">
                      Episode Title (Orange Banner)
                    </label>
                    <button
                      type="button"
                      disabled={isRevampingTitle || !url.trim()}
                      onClick={() => handleAutoRevampTitle(url)}
                      className="inline-flex items-center gap-1 text-[11px] font-semibold text-[#FF6B00] hover:text-orange-400 disabled:opacity-40 transition-colors"
                      title="Quick draft from raw YouTube title"
                    >
                      <Sparkles className={`h-3 w-3 ${isRevampingTitle ? "animate-spin" : ""}`} />
                      {isRevampingTitle ? "Drafting..." : "Draft from Title"}
                    </button>
                  </div>
                  <input
                    type="text"
                    value={title}
                    onChange={(e) => setTitle(e.target.value)}
                    placeholder="Leave blank for AI Hook extracted from spoken audio"
                    className="mt-1.5 block w-full rounded-xl border border-zinc-700 bg-zinc-900/90 px-3.5 py-2.5 text-sm font-bold uppercase tracking-wide text-white placeholder-zinc-500 focus:border-[#FF6B00] focus:outline-none focus:ring-1 focus:ring-[#FF6B00]"
                  />
                  <div className="mt-2 rounded-lg border border-orange-500/20 bg-orange-500/5 p-2.5 text-[11px] text-zinc-400 flex items-center justify-between">
                    <span>Banner Preview:</span>
                    <span className="font-extrabold text-[#FF6B00] truncate max-w-[260px]">
                      {title.trim().toUpperCase() || "AUTO-EXTRACTED FROM AUDIO HOOK"}
                    </span>
                  </div>
                </div>

                {/* Auto-Isolate Video Footage Switch & Crop Controls */}
                <div className="rounded-xl border border-zinc-800 bg-zinc-900/50 p-4 space-y-3">
                  <div className="flex items-center justify-between">
                    <div>
                      <span className="flex items-center gap-1.5 text-xs font-semibold text-zinc-200">
                        <Sparkles className="h-4 w-4 text-[#FF6B00]" />
                        Auto-Isolate Clean Video (Recommended)
                      </span>
                      <p className="text-[11px] text-zinc-400 mt-0.5">
                        Automatically crops out third-party titles above and watermarks below.
                      </p>
                    </div>
                    <label className="relative inline-flex items-center cursor-pointer">
                      <input
                        type="checkbox"
                        checked={autoCrop}
                        onChange={(e) => setAutoCrop(e.target.checked)}
                        className="sr-only peer"
                      />
                      <div className="w-9 h-5 bg-zinc-700 peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:border-zinc-300 after:border after:rounded-full after:h-4 after:w-4 after:transition-all peer-checked:bg-[#FF6B00]"></div>
                    </label>
                  </div>

                  {/* Manual Fine-Tuning Sliders */}
                  <div className="pt-2 border-t border-zinc-800/80 space-y-3">
                    {/* Top Crop */}
                    <div className="space-y-1">
                      <div className="flex items-center justify-between text-xs">
                        <span className="flex items-center gap-1 text-zinc-300 font-medium">
                          <Scissors className="h-3.5 w-3.5 text-zinc-400" />
                          Top Title Crop (Manual fine-tune)
                        </span>
                        <span className="rounded bg-zinc-800 px-1.5 py-0.5 text-[11px] font-bold text-zinc-300">
                          {cropTop}px
                        </span>
                      </div>
                      <input
                        type="range"
                        min="0"
                        max="160"
                        step="10"
                        value={cropTop}
                        onChange={(e) => setCropTop(Number(e.target.value))}
                        className="w-full accent-[#FF6B00]"
                      />
                    </div>

                    {/* Bottom Crop */}
                    <div className="space-y-1">
                      <div className="flex items-center justify-between text-xs">
                        <span className="flex items-center gap-1 text-zinc-300 font-medium">
                          <Scissors className="h-3.5 w-3.5 text-zinc-400" />
                          Bottom Watermark Crop (Manual fine-tune)
                        </span>
                        <span className="rounded bg-zinc-800 px-1.5 py-0.5 text-[11px] font-bold text-zinc-300">
                          {cropBottom}px
                        </span>
                      </div>
                      <input
                        type="range"
                        min="0"
                        max="160"
                        step="10"
                        value={cropBottom}
                        onChange={(e) => setCropBottom(Number(e.target.value))}
                        className="w-full accent-[#FF6B00]"
                      />
                    </div>
                  </div>
                </div>

                {/* Whisper Captions Toggle */}
                <div className="flex items-center justify-between rounded-xl border border-zinc-800 bg-zinc-900/50 p-4">
                  <div className="flex items-center gap-2.5">
                    <Captions className="h-4 w-4 text-[#FF6B00]" />
                    <div>
                      <p className="text-xs font-semibold text-zinc-200">
                        Burn Captions onto Video
                      </p>
                      <p className="text-[11px] text-zinc-400">
                        Startup Bell style: synced 3–5 word dark pill subtitles inside the video frame.
                      </p>
                    </div>
                  </div>
                  <input
                    type="checkbox"
                    checked={captions}
                    onChange={(e) => setCaptions(e.target.checked)}
                    className="h-4 w-4 rounded border-zinc-700 bg-zinc-800 text-[#FF6B00] focus:ring-[#FF6B00]"
                  />
                </div>

                {/* Watermark Removal Toggle */}
                <div className="flex items-center justify-between rounded-xl border border-zinc-800 bg-zinc-900/50 p-4">
                  <div className="flex items-center gap-2.5">
                    <Eraser className="h-4 w-4 text-[#FF6B00]" />
                    <div>
                      <p className="text-xs font-semibold text-zinc-200">
                        Remove Watermarks
                      </p>
                      <p className="text-[11px] text-zinc-400">
                        Gemini finds logos, handles &amp; URLs on the footage; they are filled in, never cropped.
                      </p>
                    </div>
                  </div>
                  <input
                    type="checkbox"
                    checked={removeWatermark}
                    onChange={(e) => setRemoveWatermark(e.target.checked)}
                    className="h-4 w-4 rounded border-zinc-700 bg-zinc-800 text-[#FF6B00] focus:ring-[#FF6B00]"
                  />
                </div>

                {/* Auto-Schedule to Postiz Toggle */}
                <div className="flex items-center justify-between rounded-xl border border-zinc-800 bg-zinc-900/50 p-4">
                  <div className="flex items-center gap-2.5">
                    <UploadCloud className="h-4 w-4 text-[#FF6B00]" />
                    <div>
                      <div className="flex items-center gap-2">
                        <p className="text-xs font-semibold text-zinc-200">
                          Auto-Schedule to Postiz
                        </p>
                        <span className="rounded bg-[#FF6B00]/20 px-1.5 py-0.5 text-[10px] font-bold text-[#FF6B00] border border-[#FF6B00]/30">
                          6:00 PM WAT
                        </span>
                      </div>
                      <p className="text-[11px] text-zinc-400">
                        AI crafts SEO title/tags &amp; queues directly to YouTube.
                      </p>
                    </div>
                  </div>
                  <input
                    type="checkbox"
                    checked={autoSchedule}
                    onChange={(e) => setAutoSchedule(e.target.checked)}
                    className="h-4 w-4 rounded border-zinc-700 bg-zinc-800 text-[#FF6B00] focus:ring-[#FF6B00]"
                  />
                </div>

                {error && (
                  <div className="flex items-center gap-2 rounded-xl bg-red-950/40 border border-red-800/60 p-3 text-xs text-red-300">
                    <AlertCircle className="h-4 w-4 shrink-0 text-red-400" />
                    <span>{error}</span>
                  </div>
                )}

                {/* THE PRIMARY ACTION BUTTON */}
                <button
                  type="submit"
                  disabled={loading}
                  className="flex w-full items-center justify-center gap-2.5 rounded-xl bg-[#FF6B00] py-4 text-base font-extrabold text-white shadow-lg shadow-orange-500/30 transition-all hover:bg-[#e56000] active:scale-[0.99] disabled:opacity-50"
                >
                  {loading ? (
                    <>
                      <Loader2 className="h-5 w-5 animate-spin" />
                      Building Startup Daily Short...
                    </>
                  ) : (
                    <>
                      <Sparkles className="h-5 w-5" />
                      GENERATE STARTUP DAILY SHORT
                    </>
                  )}
                </button>
              </form>
            </div>
          </div>

          {/* Right Column: Execution Cycle & Video Player (7 cols) */}
          <div className="space-y-6 lg:col-span-7">
            {/* Real-time Stepper & Progress Card */}
            <div className="rounded-2xl border border-zinc-800 bg-[#121217] p-6 shadow-xl space-y-5">
              <div className="flex items-center justify-between border-b border-zinc-800/80 pb-3">
                <div className="flex items-center gap-2">
                  <span className="flex h-5 w-5 items-center justify-center rounded-full bg-[#FF6B00] text-[11px] font-extrabold text-white">
                    2
                  </span>
                  <h2 className="text-base font-bold text-white">Full Cycle Progress</h2>
                </div>
                {job && (
                  <span className="rounded-md bg-orange-500/10 px-2.5 py-0.5 text-xs font-extrabold text-[#FF6B00] border border-orange-500/20">
                    {job.progress}%
                  </span>
                )}
              </div>

              {/* Progress Bar */}
              <div className="h-3 w-full overflow-hidden rounded-full bg-zinc-800/80 p-0.5">
                <div
                  className="h-full rounded-full bg-gradient-to-r from-[#FF6B00] to-amber-400 transition-all duration-500 ease-out shadow-sm shadow-orange-500/50"
                  style={{ width: `${job?.progress || 0}%` }}
                />
              </div>

              {/* Steps Checklist */}
              <div className="space-y-2.5">
                {stages.map((stg, idx) => {
                  const isDone = currentStageIndex > idx || job?.status === "completed";
                  const isCurrent = currentStageIndex === idx && job?.status === "processing";
                  return (
                    <div
                      key={stg.key}
                      className={`flex items-center gap-3 rounded-xl px-3.5 py-2.5 transition-all ${
                        isCurrent
                          ? "bg-orange-500/10 border border-orange-500/30"
                          : isDone
                          ? "bg-emerald-950/10 border border-emerald-900/20"
                          : "bg-zinc-900/30 border border-transparent"
                      }`}
                    >
                      {isDone ? (
                        <CheckCircle2 className="h-4 w-4 text-emerald-400 shrink-0" />
                      ) : isCurrent ? (
                        <Loader2 className="h-4 w-4 text-[#FF6B00] animate-spin shrink-0" />
                      ) : (
                        <div className="h-4 w-4 rounded-full border border-zinc-700 shrink-0" />
                      )}
                      <span
                        className={`text-xs font-medium ${
                          isDone
                            ? "text-zinc-300 font-semibold"
                            : isCurrent
                            ? "text-[#FF6B00] font-bold"
                            : "text-zinc-500"
                        }`}
                      >
                        {stg.label}
                      </span>
                    </div>
                  );
                })}
              </div>

              {/* Live Terminal Log Stream */}
              <div className="overflow-hidden rounded-xl border border-zinc-800 bg-[#09090d]">
                <div className="flex items-center justify-between border-b border-zinc-800 bg-zinc-900/70 px-3.5 py-2 text-[11px] font-mono text-zinc-400">
                  <span className="flex items-center gap-1.5">
                    <Terminal className="h-3.5 w-3.5 text-[#FF6B00]" />
                    Real-time Pipeline Terminal
                  </span>
                  {loading && (
                    <span className="flex items-center gap-1 text-[#FF6B00]">
                      <span className="h-1.5 w-1.5 rounded-full bg-[#FF6B00] animate-ping" />
                      streaming
                    </span>
                  )}
                </div>
                <div className="max-h-44 overflow-y-auto p-3 font-mono text-[11px] leading-relaxed text-zinc-300 space-y-1">
                  {!job?.logs || job.logs.length === 0 ? (
                    <p className="text-zinc-600 italic">
                      Logs will stream here in real time once you click &quot;Generate Startup Daily Short&quot;...
                    </p>
                  ) : (
                    job.logs.map((line, i) => (
                      <div key={i} className="whitespace-pre-wrap">
                        {line}
                      </div>
                    ))
                  )}
                  <div ref={logsEndRef} />
                </div>
              </div>
            </div>

            {/* Rendered Video Preview Card */}
            {videoStreamUrl && (
              <div className="rounded-2xl border border-zinc-800 bg-[#121217] p-6 shadow-2xl space-y-5 animate-in fade-in duration-500">
                <div className="flex items-center justify-between border-b border-zinc-800 pb-3">
                  <div className="flex items-center gap-2">
                    <CheckCircle2 className="h-5 w-5 text-emerald-400" />
                    <h3 className="text-base font-bold text-white">
                      Render Complete & Verified
                    </h3>
                  </div>
                  <a
                    href={videoStreamUrl}
                    download={job?.output_filename || "startup_daily_short.mp4"}
                    className="inline-flex items-center gap-1.5 rounded-lg bg-zinc-800 px-3 py-1.5 text-xs font-semibold text-white hover:bg-zinc-700 transition-colors"
                  >
                    <Download className="h-3.5 w-3.5 text-[#FF6B00]" />
                    Download MP4
                  </a>
                </div>

                {/* 9:16 Video Frame */}
                <div className="flex justify-center py-2">
                  <div className="relative aspect-[9/16] w-full max-w-[280px] overflow-hidden rounded-2xl bg-black shadow-2xl border-2 border-zinc-700">
                    <video
                      src={videoStreamUrl}
                      controls
                      autoPlay
                      loop
                      className="h-full w-full object-contain"
                    />
                  </div>
                </div>

                {/* Action Card: Postiz Channel Dispatch */}
                {job?.postiz_preview_url || postizScheduleSuccess ? (
                  <div className="rounded-xl border border-emerald-500/40 bg-emerald-950/20 p-4 space-y-3 animate-in fade-in">
                    <div className="flex items-center justify-between">
                      <div className="flex items-center gap-2">
                        <CheckCircle2 className="h-4 w-4 text-emerald-400" />
                        <span className="text-xs font-bold text-emerald-300">
                          Queued on Startup Daily YouTube!
                        </span>
                      </div>
                      <span className="rounded bg-emerald-500/10 border border-emerald-500/30 px-2 py-0.5 text-[10px] font-bold text-emerald-300">
                        {job?.postiz_scheduled_date || postizScheduleSuccess?.scheduledDate || "6:00 PM WAT"}
                      </span>
                    </div>
                    <p className="text-[11px] text-zinc-300">
                      The video short and AI SEO metadata were successfully dispatched to Postiz.
                    </p>
                    <div className="flex items-center gap-3">
                      <a
                        href={job?.postiz_preview_url || postizScheduleSuccess?.previewUrl}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-600 px-3.5 py-2 text-xs font-bold text-white hover:bg-emerald-500 transition-colors shadow"
                      >
                        <ExternalLink className="h-3.5 w-3.5" />
                        View / Edit in Postiz Calendar
                      </a>
                      <button
                        type="button"
                        onClick={handleOpenPostizModal}
                        className="inline-flex items-center gap-1 text-xs text-zinc-400 hover:text-zinc-200 transition-colors"
                      >
                        Reschedule / Edit
                      </button>
                    </div>
                  </div>
                ) : (
                  <div className="rounded-xl border border-orange-500/30 bg-orange-500/10 p-4">
                    <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
                      <div>
                        <p className="text-xs font-bold text-white">
                          Dispatch to Startup Daily YouTube Shorts
                        </p>
                        <p className="text-[11px] text-zinc-400">
                          Ready to queue on YouTube channel: <strong>Startup Daily</strong>
                        </p>
                      </div>
                      <button
                        type="button"
                        onClick={handleOpenPostizModal}
                        className="inline-flex items-center justify-center gap-1.5 rounded-lg bg-[#FF6B00] px-4 py-2.5 text-xs font-extrabold text-white shadow-md hover:bg-[#e56000] transition-colors"
                      >
                        <UploadCloud className="h-4 w-4" />
                        Post via Postiz
                      </button>
                    </div>
                  </div>
                )}
              </div>
            )}
          </div>
        </div>
      </main>

      {/* Review & Schedule Postiz Modal */}
      {isPostizModalOpen && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/80 backdrop-blur-sm p-4 overflow-y-auto">
          <div className="relative w-full max-w-xl rounded-2xl border border-zinc-800 bg-[#121217] shadow-2xl p-6 space-y-5 animate-in zoom-in-95 duration-200">
            {/* Modal Header */}
            <div className="flex items-center justify-between border-b border-zinc-800 pb-3">
              <div className="flex items-center gap-2">
                <UploadCloud className="h-5 w-5 text-[#FF6B00]" />
                <h3 className="text-base font-bold text-white">
                  Schedule to Startup Daily YouTube
                </h3>
              </div>
              <button
                type="button"
                onClick={() => setIsPostizModalOpen(false)}
                className="rounded-lg p-1 text-zinc-400 hover:bg-zinc-800 hover:text-white transition-colors"
              >
                <X className="h-5 w-5" />
              </button>
            </div>

            {postizScheduleSuccess ? (
              <div className="py-6 text-center space-y-4">
                <div className="mx-auto flex h-14 w-14 items-center justify-center rounded-full bg-emerald-500/20 text-emerald-400 border border-emerald-500/30">
                  <CheckCircle2 className="h-8 w-8" />
                </div>
                <div>
                  <h4 className="text-lg font-bold text-white">Successfully Dispatched to Postiz!</h4>
                  <p className="text-xs text-zinc-400 mt-1">
                    Scheduled for <strong>{postizScheduleSuccess.scheduledDate}</strong> on channel <strong>Startup Daily</strong>
                  </p>
                </div>
                <div className="pt-2 flex justify-center gap-3">
                  <a
                    href={postizScheduleSuccess.previewUrl}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="inline-flex items-center gap-1.5 rounded-xl bg-emerald-600 px-5 py-2.5 text-xs font-bold text-white hover:bg-emerald-500 transition-colors shadow-lg"
                  >
                    <ExternalLink className="h-4 w-4" />
                    Open in Postiz Dashboard
                  </a>
                  <button
                    type="button"
                    onClick={() => setIsPostizModalOpen(false)}
                    className="rounded-xl bg-zinc-800 px-4 py-2.5 text-xs font-semibold text-zinc-300 hover:bg-zinc-700 transition-colors"
                  >
                    Close
                  </button>
                </div>
              </div>
            ) : isFetchingMeta ? (
              <div className="py-12 text-center space-y-3">
                <Loader2 className="mx-auto h-8 w-8 text-[#FF6B00] animate-spin" />
                <p className="text-sm font-semibold text-zinc-300">
                  Crafting SEO metadata with Gemini AI...
                </p>
                <p className="text-xs text-zinc-500">
                  Generating dynamic synopsis, ranking tags, hashtags &amp; optimal Lagos slot.
                </p>
              </div>
            ) : (
              <div className="space-y-4 text-xs">
                {/* Optimal Slot Callout */}
                <div className="flex items-center justify-between rounded-xl border border-orange-500/30 bg-orange-500/10 px-3.5 py-2.5">
                  <span className="flex items-center gap-2 text-zinc-200 font-semibold">
                    <Clock className="h-4 w-4 text-[#FF6B00]" />
                    Optimal Shorts Window:
                  </span>
                  <span className="rounded bg-[#FF6B00] px-2 py-0.5 text-[11px] font-extrabold text-white">
                    {postizForm.scheduledDateFormatted || "Today at 06:00 PM WAT"}
                  </span>
                </div>

                {/* Title */}
                <div className="space-y-1.5">
                  <label className="font-semibold text-zinc-300 flex items-center justify-between">
                    <span>YouTube Title (Title Case + #shorts)</span>
                    <span className="text-[10px] text-zinc-500">{postizForm.title.length}/100</span>
                  </label>
                  <input
                    type="text"
                    value={postizForm.title}
                    onChange={(e) => setPostizForm({ ...postizForm, title: e.target.value })}
                    className="w-full rounded-xl border border-zinc-800 bg-zinc-900/70 px-3.5 py-2.5 text-xs text-zinc-100 focus:border-[#FF6B00] focus:outline-none"
                  />
                </div>

                {/* Description Preview & Editor */}
                <div className="space-y-1.5">
                  <label className="font-semibold text-zinc-300 flex items-center justify-between">
                    <span>Description (Dynamic AI Synopsis + Evergreen Template)</span>
                  </label>
                  <textarea
                    rows={6}
                    value={postizForm.description}
                    onChange={(e) => setPostizForm({ ...postizForm, description: e.target.value })}
                    className="w-full font-mono text-[11px] rounded-xl border border-zinc-800 bg-zinc-900/70 p-3 text-zinc-200 focus:border-[#FF6B00] focus:outline-none leading-relaxed"
                  />
                </div>

                {/* Search Tags */}
                <div className="space-y-1.5">
                  <label className="font-semibold text-zinc-300">
                    YouTube Search Tags (comma separated)
                  </label>
                  <input
                    type="text"
                    value={postizForm.tags}
                    onChange={(e) => setPostizForm({ ...postizForm, tags: e.target.value })}
                    className="w-full rounded-xl border border-zinc-800 bg-zinc-900/70 px-3.5 py-2.5 text-xs text-zinc-100 focus:border-[#FF6B00] focus:outline-none"
                    placeholder="Palmer Luckey, Anduril, startup hiring, tech founder..."
                  />
                </div>

                {/* Post Type Selector */}
                <div className="space-y-1.5 pt-1">
                  <label className="font-semibold text-zinc-300">Dispatch Mode</label>
                  <div className="grid grid-cols-3 gap-2">
                    <button
                      type="button"
                      onClick={() => setPostizForm({ ...postizForm, postType: "schedule" })}
                      className={`rounded-xl border px-3 py-2 text-center transition-all ${
                        postizForm.postType === "schedule"
                          ? "border-[#FF6B00] bg-orange-500/10 text-white font-bold"
                          : "border-zinc-800 bg-zinc-900/40 text-zinc-400 hover:text-zinc-200"
                      }`}
                    >
                      Schedule (6 PM WAT)
                    </button>
                    <button
                      type="button"
                      onClick={() => setPostizForm({ ...postizForm, postType: "draft" })}
                      className={`rounded-xl border px-3 py-2 text-center transition-all ${
                        postizForm.postType === "draft"
                          ? "border-[#FF6B00] bg-orange-500/10 text-white font-bold"
                          : "border-zinc-800 bg-zinc-900/40 text-zinc-400 hover:text-zinc-200"
                      }`}
                    >
                      Save as Draft
                    </button>
                    <button
                      type="button"
                      onClick={() => setPostizForm({ ...postizForm, postType: "now" })}
                      className={`rounded-xl border px-3 py-2 text-center transition-all ${
                        postizForm.postType === "now"
                          ? "border-[#FF6B00] bg-orange-500/10 text-white font-bold"
                          : "border-zinc-800 bg-zinc-900/40 text-zinc-400 hover:text-zinc-200"
                      }`}
                    >
                      Publish Now
                    </button>
                  </div>
                </div>

                {postizError && (
                  <div className="rounded-xl bg-red-950/40 border border-red-800/60 p-3 text-red-300 flex items-center gap-2">
                    <AlertCircle className="h-4 w-4 shrink-0 text-red-400" />
                    <span>{postizError}</span>
                  </div>
                )}

                {/* Modal Footer Actions */}
                <div className="flex items-center justify-end gap-3 pt-3 border-t border-zinc-800">
                  <button
                    type="button"
                    onClick={() => setIsPostizModalOpen(false)}
                    className="rounded-xl px-4 py-2.5 text-xs font-semibold text-zinc-400 hover:text-white transition-colors"
                  >
                    Cancel
                  </button>
                  <button
                    type="button"
                    disabled={isScheduling}
                    onClick={handleConfirmPostizSchedule}
                    className="inline-flex items-center gap-2 rounded-xl bg-[#FF6B00] px-5 py-2.5 text-xs font-extrabold text-white shadow-lg hover:bg-[#e56000] transition-colors disabled:opacity-50"
                  >
                    {isScheduling ? (
                      <>
                        <Loader2 className="h-4 w-4 animate-spin" />
                        Queueing in Postiz...
                      </>
                    ) : (
                      <>
                        <Send className="h-4 w-4" />
                        {postizForm.postType === "schedule"
                          ? "Confirm & Schedule (6 PM WAT)"
                          : postizForm.postType === "draft"
                          ? "Save Draft to Postiz"
                          : "Publish to YouTube Now"}
                      </>
                    )}
                  </button>
                </div>
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
}

function ServiceBadge({ on, label }: { on: boolean; label: string }) {
  return (
    <span
      title={on ? `${label} key found` : `Add the ${label} key to .env to turn this on`}
      className={`inline-flex items-center gap-1.5 rounded-full px-3 py-1 text-xs font-semibold border ${
        on
          ? "bg-emerald-500/10 text-emerald-400 border-emerald-500/20"
          : "bg-zinc-800/60 text-zinc-400 border-zinc-700"
      }`}
    >
      <span className={`h-1.5 w-1.5 rounded-full ${on ? "bg-emerald-400" : "bg-zinc-500"}`} />
      {label} {on ? "ready" : "off"}
    </span>
  );
}
