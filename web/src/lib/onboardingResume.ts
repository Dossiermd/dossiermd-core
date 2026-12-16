// The wizard's resume marker: a hand-off point for a step that leaves the page (connecting a
// device) and must come back to the same step. Holds step keys and item kind/id/href only — never
// labels, which can carry health values — in sessionStorage; ignored when stale (over an hour) or
// for another user. Cleared on every session boundary (sign-in, sign-out): `lib/api.ts` lists
// RESUME_KEY in LOCAL_PHI_KEYS. This file must stay free of api.ts imports.
import { genericRecapLabel, type RecapItem, type RecapKind } from "./onboardingRecap";

export const RESUME_KEY = "dm_onboarding_resume";
export const RESUME_MAX_AGE_MS = 60 * 60 * 1000;

export interface ResumeMarker {
  userId: string;
  step: string;
  saved: RecapItem[];
}

const KINDS: RecapKind[] = [
  "person", "record", "measurement", "document", "medication", "lab", "relative", "invite", "emailIn",
  "device", "target",
];

export function saveResume(m: ResumeMarker, now: number = Date.now()): void {
  try {
    const saved = m.saved.map(({ kind, id, href }) => ({ kind, id, href }));
    sessionStorage.setItem(RESUME_KEY, JSON.stringify({ userId: m.userId, step: m.step, saved, at: now }));
  } catch {
    // Storage blocked or full: the wizard simply won't resume.
  }
}

/** The marker for this user, or null when missing, malformed, stale or another user's. Read-only. */
export function takeResume(
  userId: string,
  now: number = Date.now(),
): { step: string; saved: RecapItem[] } | null {
  try {
    const raw = sessionStorage.getItem(RESUME_KEY);
    if (!raw) return null;
    const m = JSON.parse(raw) as Partial<ResumeMarker> & { at?: unknown };
    if (!m || typeof m !== "object") return null;
    if (m.userId !== userId || typeof m.step !== "string" || !Array.isArray(m.saved)) return null;
    if (typeof m.at !== "number" || now - m.at > RESUME_MAX_AGE_MS || now < m.at) return null;
    const saved: RecapItem[] = [];
    for (const raw of m.saved as unknown[]) {
      const it = raw as { kind?: unknown; id?: unknown; href?: unknown } | null;
      if (!it || typeof it !== "object") continue;
      if (!KINDS.includes(it.kind as RecapKind) || typeof it.href !== "string" || !it.href.startsWith("/")) continue;
      const kind = it.kind as RecapKind;
      saved.push({
        kind,
        ...(typeof it.id === "string" ? { id: it.id } : {}),
        label: genericRecapLabel(kind),
        href: it.href,
      });
    }
    return { step: m.step, saved };
  } catch {
    return null;
  }
}

export function clearResume(): void {
  try {
    sessionStorage.removeItem(RESUME_KEY);
  } catch {
    // Nothing to clear.
  }
}
