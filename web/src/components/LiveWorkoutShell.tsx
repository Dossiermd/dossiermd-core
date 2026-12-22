// Live-workout hardening helpers: the persisted in-progress draft (localStorage,
// survives a reload/crash), the resume banner, the minimized floating pill, a best-effort
// screen wake lock, and the small WebAudio cues (set tick / PR / rest-end chime). The
// full-screen live dialog itself lives in AddWorkoutDialog (`live` mode) — these are the
// shared plumbing pieces it and ExercisePage both need.
// Android twin: `ui/WorkoutDraft.kt` + the live-session handling in `ui/ExerciseScreen.kt`.

import { Timer } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { LOCAL_PHI_CLEARED_EVENT, SESSION_ENDED_EVENT, WORKOUT_DRAFT_KEY as DRAFT_KEY } from "@/lib/api";
import type { WorkoutExercise, WorkoutSet } from "@/lib/types";
import { useFormatPreferences } from "@/lib/formatPreferences";
import { formatTime } from "@/lib/utils";

// --- draft persistence ------------------------------------------------------------------

// DRAFT_KEY itself is declared in lib/api beside the token key: ending a session must wipe the
// draft too (sign-out used to leave this decrypted session in plaintext localStorage).
const DRAFT_EVENT = "dm-workout-draft";

// Ending a session VOIDS the draft a live editor is still holding in memory. Sign-out unmounts
// the editor, but a request-level 401 only clears the tokens — nothing nulls `user`, so the
// editor stays mounted and its next keystroke would re-persist exactly what `clearLocalPHI` just
// removed. Writes stay suppressed until a live session is opened AFRESH
// (`setLiveWorkoutOpen(true)`), which the editor that was already open when the session died
// never does.
let draftVoided = false;
if (typeof window !== "undefined") {
  window.addEventListener(LOCAL_PHI_CLEARED_EVENT, () => {
    draftVoided = true;
    window.dispatchEvent(new Event(DRAFT_EVENT)); // banner/pill re-read the now-empty key
  });
  // Signing out also takes the whole app to the sign-in page, so the live dialog is gone before it
  // could say anything itself. This notice outlives it (the Toaster is a polite live region) and
  // stays until dismissed: someone mid-set may not look at the screen for minutes.
  window.addEventListener(SESSION_ENDED_EVENT, () => {
    if (liveOpenCount === 0) return;
    toast.warning("Your workout in progress was closed", {
      id: "workout-not-kept",
      description: "You've been signed out, so it wasn't kept. Sign in again to log it.",
      duration: Infinity,
    });
  });
}

// TWIN: Android ExerciseScreen.kt EditSet / iOS WorkoutEditor.swift EditSet.
// Raw inputs belong to the editor/draft, survive field unmounts and never enter API bodies.
export type WorkoutInputField = "weight" | "reps" | "distance_m" | "duration_seconds" | "rpe" | "rir";
export type WorkoutDraftSet = WorkoutSet & { inputs?: Partial<Record<WorkoutInputField, string>> };
export type WorkoutDraftExercise = Omit<WorkoutExercise, "sets"> & { sets: WorkoutDraftSet[] };

/** The serialised in-progress live session — everything needed to resume after a reload. */
export interface WorkoutDraft {
  familyId: string;
  memberId: string;
  loggedOn: string;
  startedAtMs: number | null;
  activity: string;
  title: string;
  notes: string;
  studio: string;
  instructor: string;
  exercises: WorkoutDraftExercise[];
  /** Routine the session was started from (drives the "Update routine" offer on save). */
  routineId: string | null;
  savedAt: number;
}

export function loadWorkoutDraft(): WorkoutDraft | null {
  if (typeof localStorage === "undefined") return null;
  try {
    const raw = localStorage.getItem(DRAFT_KEY);
    if (!raw) return null;
    const d = JSON.parse(raw) as WorkoutDraft;
    return d && d.familyId && d.memberId && Array.isArray(d.exercises) ? d : null;
  } catch {
    return null;
  }
}

export function saveWorkoutDraft(draft: WorkoutDraft): void {
  if (draftVoided) return; // the session this draft belongs to has ended — see [draftVoided]
  try {
    localStorage.setItem(DRAFT_KEY, JSON.stringify(draft));
    window.dispatchEvent(new Event(DRAFT_EVENT));
  } catch {
    // Quota/blocked storage — the draft is best-effort, never break the editor.
  }
}

export function clearWorkoutDraft(): void {
  try {
    localStorage.removeItem(DRAFT_KEY);
    window.dispatchEvent(new Event(DRAFT_EVENT));
  } catch {
    // ignore
  }
}

// "A live session dialog is currently open/minimized" flag, so the resume banner doesn't
// offer a second entry point to the session that's already running. Same-tab state is a
// module counter; OTHER tabs are covered by a BroadcastChannel ping/alive handshake —
// without it a second tab would show the banner for the session running in the first tab,
// and resuming there makes two editors clobber the single draft key last-writer-wins.
const LIVE_OPEN_EVENT = "dm-workout-live-open";
const LIVE_CHANNEL = "dm-workout-live";
let liveOpenCount = 0;
let remoteAliveAt = 0; // last time ANOTHER tab confirmed a running live session
let bc: BroadcastChannel | null | undefined;

function liveChannel(): BroadcastChannel | null {
  if (bc !== undefined) return bc;
  if (typeof BroadcastChannel === "undefined") {
    bc = null;
    return bc;
  }
  bc = new BroadcastChannel(LIVE_CHANNEL);
  bc.addEventListener("message", (e: MessageEvent) => {
    if (e.data === "ping" && liveOpenCount > 0) bc?.postMessage("alive");
    if (e.data === "alive") {
      remoteAliveAt = Date.now();
      window.dispatchEvent(new Event(LIVE_OPEN_EVENT));
    }
  });
  return bc;
}

export function setLiveWorkoutOpen(open: boolean): void {
  if (open) draftVoided = false; // a live session opened inside THIS session may persist again
  liveOpenCount = Math.max(0, liveOpenCount + (open ? 1 : -1));
  if (open) liveChannel()?.postMessage("alive"); // announce to other tabs immediately
  window.dispatchEvent(new Event(LIVE_OPEN_EVENT));
}

export function useLiveWorkoutOpen(): boolean {
  const [open, setOpen] = useState(liveOpenCount > 0);
  useEffect(() => {
    // "Open" = this tab, or another tab that answered a ping within the last cycle+slack.
    const refresh = () => setOpen(liveOpenCount > 0 || Date.now() - remoteAliveAt < 7_000);
    refresh();
    window.addEventListener(LIVE_OPEN_EVENT, refresh);
    liveChannel()?.postMessage("ping");
    const t = setInterval(() => {
      liveChannel()?.postMessage("ping");
      refresh(); // also expires a stale remote flag once the other tab stops answering
    }, 5_000);
    return () => {
      window.removeEventListener(LIVE_OPEN_EVENT, refresh);
      clearInterval(t);
    };
  }, []);
  return open;
}

/** The current draft (live-updating across same-tab writes) + a discard action. */
export function useWorkoutDraft(): [WorkoutDraft | null, () => void] {
  const [draft, setDraft] = useState<WorkoutDraft | null>(() => loadWorkoutDraft());
  useEffect(() => {
    const refresh = () => setDraft(loadWorkoutDraft());
    window.addEventListener(DRAFT_EVENT, refresh);
    window.addEventListener("storage", refresh); // another tab
    return () => {
      window.removeEventListener(DRAFT_EVENT, refresh);
      window.removeEventListener("storage", refresh);
    };
  }, []);
  const discard = useCallback(() => clearWorkoutDraft(), []);
  return [draft, discard];
}

/** "Resume workout in progress?" banner — shown when a persisted live draft exists. */
export function ResumeWorkoutBanner({
  draft,
  onResume,
  onDiscard,
}: {
  draft: WorkoutDraft;
  onResume: () => void;
  onDiscard: () => void;
}) {
  const formatContext = useFormatPreferences();
  const startedLabel = draft.startedAtMs != null
    ? formatTime(draft.startedAtMs, formatContext)
    : null;
  return (
    <div className="mb-5 flex flex-wrap items-center justify-between gap-2 rounded-xl border border-primary/30 bg-primary/5 px-4 py-3">
      <p className="flex items-center gap-2 text-sm font-medium">
        <Timer className="size-4 shrink-0 text-primary" aria-hidden />
        Resume workout in progress?
        {startedLabel && (
          <span className="font-normal text-muted-foreground">started {startedLabel}</span>
        )}
      </p>
      <div className="flex gap-2">
        <Button size="sm" onClick={onResume}>
          Resume
        </Button>
        <Button variant="outline" size="sm" onClick={onDiscard}>
          Discard
        </Button>
      </div>
    </div>
  );
}

// --- minimized floating pill ------------------------------------------------------------

/** The bottom-right floating pill a minimized live session collapses to — running clock,
 *  click to reopen. Rendered while the full-screen live dialog is minimized. */
export function MinimizedWorkoutPill({
  startedAtMs,
  nowMs,
  onOpen,
}: {
  startedAtMs: number | null;
  nowMs: number;
  onOpen: () => void;
}) {
  const s = startedAtMs ? Math.max(0, Math.floor((nowMs - startedAtMs) / 1000)) : 0;
  const clock = `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
  return (
    <button
      type="button"
      onClick={onOpen}
      aria-label={`Reopen workout in progress · ${clock} elapsed`}
      className="fixed bottom-4 right-4 z-50 flex items-center gap-2 rounded-full bg-primary px-4 py-2.5 text-sm font-semibold tabular-nums text-primary-foreground shadow-lg transition-transform hover:scale-105"
    >
      <Timer className="size-4" aria-hidden />
      {clock}
    </button>
  );
}

// --- keep-screen-on (best-effort) -------------------------------------------------------

interface WakeLockSentinelLike {
  release: () => Promise<void>;
}

/** Hold a screen wake lock while `active` (live session running) — best-effort: silently
 *  no-ops where the Wake Lock API is missing/denied, and re-acquires after tab switches. */
export function useWakeLock(active: boolean): void {
  useEffect(() => {
    if (!active) return;
    let lock: WakeLockSentinelLike | null = null;
    let stopped = false;
    const nav = navigator as Navigator & {
      wakeLock?: { request: (type: "screen") => Promise<WakeLockSentinelLike> };
    };
    const acquire = async () => {
      try {
        const l = await nav.wakeLock?.request("screen");
        if (stopped) void l?.release();
        else lock = l ?? null;
      } catch {
        // Denied / low battery — fine, the draft persistence covers a sleeping screen.
      }
    };
    void acquire();
    const onVisible = () => {
      if (document.visibilityState === "visible") void acquire();
    };
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      stopped = true;
      document.removeEventListener("visibilitychange", onVisible);
      void lock?.release().catch(() => undefined);
    };
  }, [active]);
}

export function prefersReducedMotion(): boolean {
  return (
    typeof window !== "undefined" &&
    window.matchMedia?.("(prefers-reduced-motion: reduce)").matches === true
  );
}

// --- audio cues (WebAudio, no assets) ---------------------------------------------------

let audioCtx: AudioContext | null = null;

function tone(freq: number, ms: number, delayMs = 0, volume = 0.05): void {
  try {
    audioCtx ??= new AudioContext();
    const ctx = audioCtx;
    const start = ctx.currentTime + delayMs / 1000;
    const osc = ctx.createOscillator();
    const gain = ctx.createGain();
    osc.type = "sine";
    osc.frequency.value = freq;
    gain.gain.setValueAtTime(volume, start);
    gain.gain.exponentialRampToValueAtTime(0.0001, start + ms / 1000);
    osc.connect(gain).connect(ctx.destination);
    osc.start(start);
    osc.stop(start + ms / 1000);
  } catch {
    // No audio context (autoplay policy, headless) — cues are optional.
  }
}

/** Short click on completing a set. */
export function playSetTick(): void {
  tone(880, 60);
}

/** Two rising notes on a PR set — quiet and factual, never confetti. */
export function playPrChime(): void {
  tone(660, 90);
  tone(880, 140, 100);
}

/** Rest-timer-done chime (paired with vibration + the visual flash). */
export function playRestChime(): void {
  tone(1046.5, 160);
  tone(1318.5, 220, 170);
}
