// Shared journal logic — mood scale, factor suggestions, writing prompts, and the
// on-device "what affects your mood" insight math. Kept in one place so the page and its
// cards agree, and mirrored across clients.
//
// TWIN: Android `ui/JournalScreen.kt` (MOODS, moodColor, FACTOR_SUGGESTIONS, PROMPTS,
// promptForDate, journalQuestion, streakDays, moodInsights, averageMood) ↔ iOS `Screens/JournalScreen.swift`.
// Change all three together. All journal analytics are on-device and NEVER leave the app —
// the journal is excluded from every report/share and from the RAG/assistant index.

import { addDaysIso } from "@/lib/utils";

export interface Mood {
  value: number;
  emoji: string;
  label: string;
}

export const MOODS: Mood[] = [
  { value: 1, emoji: "😞", label: "Rough" },
  { value: 2, emoji: "😕", label: "Low" },
  { value: 3, emoji: "😐", label: "Okay" },
  { value: 4, emoji: "🙂", label: "Good" },
  { value: 5, emoji: "😄", label: "Great" },
];

export const moodEmoji = (m: number | null | undefined): string | null =>
  MOODS.find((x) => x.value === m)?.emoji ?? null;

export const moodLabel = (m: number | null | undefined): string | null =>
  MOODS.find((x) => x.value === m)?.label ?? null;

// A diverging 5-step ramp (rough→great) used to colour the mood calendar, tuned to read on
// both light and dark backgrounds. `null` mood (logged without a rating) uses a neutral
// muted swatch, handled by the caller.
const MOOD_COLORS: Record<number, string> = {
  1: "#c2544d", // rough — muted rose
  2: "#d98a4e", // low — amber
  3: "#d9b64e", // okay — gold
  4: "#7faa6e", // good — sage
  5: "#3f9b72", // great — teal-green (near the app's primary)
};

export const moodColor = (m: number | null | undefined): string | null =>
  m == null ? null : (MOOD_COLORS[m] ?? null);

// Curated factor/activity/symptom suggestions shown as one-tap chips in the editor — the
// "structured enough to correlate" nudge (Bearable/Daylio). Free text always works too; the
// person's own prior tags are surfaced ahead of these.
export const FACTOR_SUGGESTIONS: string[] = [
  "good sleep",
  "poor sleep",
  "exercise",
  "stress",
  "anxious",
  "low energy",
  "fatigue",
  "pain",
  "headache",
  "nausea",
  "good day",
  "hard day",
  "work",
  "social",
  "family",
  "caffeine",
  "alcohol",
  "travel",
  "period",
  "relaxed",
  "outdoors",
  "productive",
];

// Gentle, health-aware writing prompts to soften the blank page (the "guided journaling"
// feel — with zero AI). Rotated deterministically by day so it's stable within a day.
export const PROMPTS: string[] = [
  "How did your body feel today?",
  "Any symptoms worth noting — when did they start or ease?",
  "What affected your energy today?",
  "How did you sleep, and how did it show up today?",
  "One thing that went well, and one that was hard.",
  "Has anything changed in how you're feeling since yesterday?",
  "What's on your mind about your health right now?",
  "Did anything trigger — or ease — how you felt?",
  "What did you do for yourself today?",
  "Anything you'd want to remember to tell your doctor?",
  "How's your stress, and what's driving it?",
  "What are you grateful for today?",
];

// The same prompts when a caregiver writes for someone who has no login: same order, same length.
const promptsAbout = (name: string): string[] => [
  `How did ${name}'s body feel today?`,
  "Any symptoms worth noting — when did they start or ease?",
  `What affected ${name}'s energy today?`,
  `How did ${name} sleep, and how did it show up today?`,
  "One thing that went well, and one that was hard.",
  `Has anything changed in how ${name} is feeling since yesterday?`,
  `What's on ${name}'s mind about their health right now?`,
  `Did anything trigger — or ease — how ${name} felt?`,
  `What did ${name} enjoy today?`,
  `Anything you'd want to remember to tell ${name}'s doctor?`,
  `How's ${name}'s stress, and what's driving it?`,
  `What was a good moment for ${name} today?`,
];

/** What today's entry asks. */
export const journalQuestion = (about: string | null): string =>
  `How was ${about ? `${about}'s` : "your"} day?`;

/** Who can read the journal, as the page says it. */
export const journalPrivacy = (shared: boolean, own: boolean): string =>
  shared ? "Shared with your family" : own ? "Private to you" : "Caregivers only";

/** Day-of-year, so the prompt is stable within a calendar day but rotates day to day.
 *  `about`: the person a caregiver writes for, or null in the writer's own journal. */
export function promptForDate(iso: string, about: string | null = null): string {
  const d = new Date(`${iso}T00:00:00`);
  const start = new Date(d.getFullYear(), 0, 0);
  const doy = Math.floor((d.getTime() - start.getTime()) / 86_400_000);
  const prompts = about ? promptsAbout(about) : PROMPTS;
  return prompts[((doy % prompts.length) + prompts.length) % prompts.length];
}

// Re-exported from utils rather than reimplemented: the local copy parsed at LOCAL midnight
// but formatted with toISOString() (UTC), so for any user ahead of UTC it returned the
// previous day — silently breaking the streak for ~7 months a year in the UK (BST) and
// year-round further east. Same mix that once ended a supplement course a day early.
export { addDaysIso };

/** Consecutive logged days ending today (or yesterday — an unwritten today doesn't break
 *  the streak until tomorrow). */
export function streakDays(loggedDates: Set<string>, todayIso: string): number {
  let cursor = loggedDates.has(todayIso) ? todayIso : addDaysIso(todayIso, -1);
  let run = 0;
  while (loggedDates.has(cursor)) {
    run += 1;
    cursor = addDaysIso(cursor, -1);
  }
  return run;
}

/** Mean mood over entries that carry a rating (1–5), or null if none. */
export function averageMood(moods: (number | null | undefined)[]): number | null {
  const vals = moods.filter((m): m is number => typeof m === "number");
  if (vals.length === 0) return null;
  return vals.reduce((a, b) => a + b, 0) / vals.length;
}

/**
 * Where a factor came from: a tag the person typed, a condition they linked, or a value
 * DERIVED from another domain (a short night). Derived factors let the same on-device
 * correlation answer "does sleep affect my mood?" without asking anyone to tag it by hand.
 */
export type FactorKind = "tag" | "condition" | "derived";

/** One journal day reduced to its mood + the factors it carries (free tags AND linked
 *  conditions, each a `{key,label,kind}`). The caller resolves condition ids → names. */
export interface EntryFactors {
  mood: number | null;
  factors: { key: string; label: string; kind: FactorKind }[];
}

export interface FactorImpact {
  key: string;
  label: string;
  kind: FactorKind;
  daysWith: number;
  avgWith: number;
  avgWithout: number;
  /** avgWith − avgWithout: positive = brighter days, negative = harder days. */
  delta: number;
}

/**
 * On-device "what affects your mood": for each factor, compares the mean mood on days that
 * carry it against days that don't. Only factors with at least `minN` rated days on BOTH
 * sides are returned (so we never surface a spurious "your meds worsen your mood" from two
 * data points), sorted by impact. Purely local statistics — no AI, never leaves the device.
 */
export function moodInsights(entries: EntryFactors[], minN = 3): FactorImpact[] {
  const rated = entries.filter((e): e is EntryFactors & { mood: number } => typeof e.mood === "number");
  if (rated.length < minN * 2) return [];

  // Collect each factor's canonical label/kind and the moods on days that carry it.
  const meta = new Map<string, { label: string; kind: FactorKind }>();
  const withMoods = new Map<string, number[]>();
  for (const e of rated) {
    const seen = new Set<string>(); // one vote per day per factor
    for (const f of e.factors) {
      if (seen.has(f.key)) continue;
      seen.add(f.key);
      if (!meta.has(f.key)) meta.set(f.key, { label: f.label, kind: f.kind });
      (withMoods.get(f.key) ?? withMoods.set(f.key, []).get(f.key)!).push(e.mood);
    }
  }

  const impacts: FactorImpact[] = [];
  for (const [key, w] of withMoods) {
    const withoutMoods = rated.filter((e) => !e.factors.some((f) => f.key === key)).map((e) => e.mood);
    if (w.length < minN || withoutMoods.length < minN) continue;
    const avgWith = w.reduce((a, b) => a + b, 0) / w.length;
    const avgWithout = withoutMoods.reduce((a, b) => a + b, 0) / withoutMoods.length;
    const m = meta.get(key)!;
    impacts.push({
      key,
      label: m.label,
      kind: m.kind,
      daysWith: w.length,
      avgWith,
      avgWithout,
      delta: avgWith - avgWithout,
    });
  }
  // Strongest effect first (either direction).
  return impacts.sort((a, b) => Math.abs(b.delta) - Math.abs(a.delta));
}

// --- journal visibility -----------------------------
// A diary is private to its author by default; only the author may share it, and sharing
// grants READ only. These mirror the server's `require_journal_access` rules so the UI
// hides what the API would refuse — the server stays authoritative.
// A SEALED journal (`journal_sealed`: written under a login that is no longer linked to the
// person) is closed to everyone, caregivers included — the server 403s every read and write.
// TWIN: Android `ui/JournalScreen.kt` ↔ iOS `Screens/JournalScreen.swift` — both still lag the
// sealed rule (they don't read `journal_sealed` yet; tracked as an issue).

export type JournalVisibility = "private" | "family";

/** The minimum shape these rules need — any member DTO satisfies it. */
export type JournalSubject = {
  user_id?: string | null;
  journal_visibility?: JournalVisibility | string | null;
  journal_sealed?: boolean | null;
};

/** This person's journal belongs to the signed-in user (server rule 2). A login linked to a
 *  sealed person is NOT its author — the diary was written under an earlier login. */
export function isJournalAuthor(member: JournalSubject | null | undefined, userId: string | null | undefined): boolean {
  if (!member || !userId) return false;
  return !member.journal_sealed && member.user_id === userId;
}

/**
 * Whether the signed-in user may READ this person's journal.
 * Rule 2 (own) | rules 3/4 (unclaimed person, caregiver with write access, never a viewer)
 * | rule 5 (claimed + shared with the family).
 */
export function canReadJournal(
  member: JournalSubject | null | undefined,
  userId: string | null | undefined,
  canEdit: boolean,
): boolean {
  if (!member || member.journal_sealed) return false;
  if (isJournalAuthor(member, userId)) return true;
  if (member.user_id == null) return canEdit; // caregiver of an unclaimed person
  return member.journal_visibility === "family";
}

/**
 * Whether the signed-in user may change who sees this journal. The author, or a caregiver
 * while the person is still unclaimed — never someone who merely *reads* a shared journal,
 * and never a unit owner/admin over another adult. That last exclusion is the whole point.
 */
export function canSetJournalVisibility(
  member: JournalSubject | null | undefined,
  userId: string | null | undefined,
  canEdit: boolean,
): boolean {
  if (!member || !canEdit || member.journal_sealed) return false;
  if (isJournalAuthor(member, userId)) return true;
  return member.user_id == null;
}

// --- unsaved-draft rescue ---------------------------
// Typing a diary entry and navigating away used to destroy it silently: no autosave, no
// route guard, and five in-page controls that remount the editor. These helpers are PURE
// (this module is bundled into the offline viewer — no localStorage, no providers here);
// the page owns the actual storage.

export type JournalDraft = {
  text: string;
  mood: number | null;
  tags: string[];
  conditions: string[];
  /** The seal `text` came out of, when it was made for another journal (`JournalEntry.sealed_elsewhere`). */
  sealed?: string | null;
};

/** The seal to send back while the words are still the ones it holds: sealing them again would make
 *  words from another journal look written in this one. `from`: what the form was filled from.
 *  TWIN: Android `ui/JournalDraft.kt` / iOS `UI/JournalDraft.swift`. */
export const sealedAsWritten = (text: string, from: JournalDraft[]): string | null =>
  from.find((draft) => draft.sealed && draft.text.trim() === text.trim())?.sealed ?? null;

/** A stored draft also remembers the revision (`updated_at`) of the entry it was started from, so
 * restoring it later can never lend a newer entry's revision to older words. */
export type StoredJournalDraft = JournalDraft & { base: string | null };

/** Per login, person AND day — switching any of them must not resurrect the other's draft.
 *  TWIN: Android `ui/JournalDraft.kt` / iOS `UI/JournalDraft.swift`, with `draftWorthRestoring`. */
export function draftKey(userId: string, memberId: string, date: string): string {
  return `journal-draft:${userId}:${memberId}:${date}`;
}

const sameSet = (a: string[], b: string[]): boolean =>
  a.length === b.length && [...a].sort().every((v, i) => v === [...b].sort()[i]);

/** Is this draft worth offering back? Only if it holds something AND differs from what is
 *  already saved for that day — otherwise restoring it is noise. */
export function draftWorthRestoring(
  draft: JournalDraft | null | undefined,
  saved: JournalDraft | null | undefined,
): boolean {
  if (!draft) return false;
  const empty =
    !draft.text.trim() && draft.mood == null && !draft.tags.length && !draft.conditions.length;
  if (empty) return false;
  if (!saved) return true;
  return (
    draft.text.trim() !== saved.text.trim() ||
    draft.mood !== saved.mood ||
    !sameSet(draft.tags, saved.tags) ||
    !sameSet(draft.conditions, saved.conditions)
  );
}

// --- a saved entry that is not the one the text started from -------------------------------
// A save names the revision it replaces (`expected_updated_at`, null when no entry was saved);
// the server refuses a stale one with 409 `journal_entry_conflict` and writes nothing. The editor
// then keeps the typed text, shows the saved entry beside it and lets the person choose.

/** TWIN (copy byte-identical): Android `ui/JournalDraft.kt` / iOS `UI/JournalDraft.swift`.
 *  `refused` is also the server's message in `app/api/journal.py`. */
export const JOURNAL_CONFLICT_COPY = {
  refused: "This entry changed since you opened it. Nothing was replaced.",
  changed: "A different entry is saved for this day. What you typed is still here.",
  deleted: "The saved entry for this day was deleted. What you typed is still here.",
  savedHeading: "Saved entry",
  keepMine: "Keep mine",
  useSaved: "Use the saved one",
  discardMine: "Discard mine",
  restored: "Restored what you were writing.",
  discardDraft: "Discard draft",
} as const;

/** A saved day that can't be opened (`JournalEntry.unreadable`). `damaged` never will be, so the
 *  person may replace or delete it, each after a confirmation. `locked` only lacks its key here, so
 *  nothing offers to replace or delete it. `refused` is also the server's message.
 *  The cycle page says the same of a cycle day.
 *  TWIN (copy byte-identical): Android `ui/JournalDraft.kt` / iOS `UI/JournalDraft.swift`. */
export const JOURNAL_UNREADABLE_COPY = {
  damaged: "The entry saved for this day is damaged and can't be opened.",
  locked: "The entry saved for this day is locked with a key that isn't available here, so it can't be opened or replaced.",
  replaceTitle: "Replace the damaged entry?",
  replaceBody: "What it says can't be shown. Replacing it removes it for good.",
  replaceConfirm: "Replace entry",
  refused: "The saved entry for this day can't be opened. Nothing was replaced.",
} as const;

/** Prose this browser holds no journal key for. Copy twin of the phones' `SEALED_PROSE_NOTE`. */
export const SEALED_PROSE_NOTE = "Personal diary prose is sealed with the author's journal key; only their devices can open it.";

/** What someone else sees of a shared entry the author's device has not shared the words of yet.
 *  Copy twin of the phones' `WORDS_NOT_SHARED_NOTE`. */
export const WORDS_NOT_SHARED_NOTE =
  "The words of this entry aren't shared yet. The author can share them from their own device.";

export const sealedProseNote = (entry: { author_user_id?: string | null }, userId: string | undefined): string =>
  !entry.author_user_id || entry.author_user_id === userId ? SEALED_PROSE_NOTE : WORDS_NOT_SHARED_NOTE;

/** "I agreed on this device that the family may read this journal's words" (lib/journalWords.ts). */
export const JOURNAL_SHARE_PREFIX = "dm-journal-share:";

/** TWIN (copy byte-identical): Android `ui/JournalShare.kt` / iOS `UI/JournalShare.swift`. */
export const JOURNAL_SHARE_COPY = {
  title: (unit: string) => `Share your journal with ${unit}?`,
  body: (unit: string) =>
    `Everyone in ${unit} will be able to read what you wrote on every day, and can keep a copy. ` +
    "You can make it private again, but words they have already read can't be taken back. " +
    "Backups made while it is shared keep the words too.",
  confirm: "Share my journal",
  sharing: (done: number, total: number) => `Sharing your entries: ${done} of ${total}`,
  locking: (done: number, total: number) => `Making your entries private: ${done} of ${total}`,
  notShared: "The words of some entries aren't shared from this device yet, so your family can't read them.",
  shareHere: "Share the words",
  notLocked: "Some entries aren't locked with your own key again yet.",
  lockHere: "Finish making it private",
  failed: "Not every entry could be changed. Try again.",
  noKey: "This device can't open your journal's words, so it can't share or lock them. Open the journal on a device that can.",
} as const;

/** Own entries whose words were sealed for another journal: they
 *  are never shared as they are, because a compromised server could have put them in this list.
 *  `latest`: the newest one's day as shown. TWIN (copy byte-identical): Android `ui/JournalShare.kt` /
 *  iOS `UI/JournalShare.swift`. */
export const JOURNAL_ELSEWHERE_COPY = {
  notShared: (count: number, latest: string) =>
    count === 1
      ? `Your entry for ${latest} came from another journal, so its words aren't shared. To share them, open the entry, change the words and save it.`
      : `${count} entries, the latest for ${latest}, came from another journal, so their words aren't shared. To share one, open the entry, change the words and save it.`,
  dictated:
    "The entry saved for this day came from another journal, so your note wasn't added. Open the entry in your journal and add it there.",
} as const;

export const unreadableNote = (entry: { unreadable?: "damaged" | "locked" | null } | null): string | null =>
  entry?.unreadable ? JOURNAL_UNREADABLE_COPY[entry.unreadable] : null;

/** The save or delete named a version that is no longer the saved one, or a saved entry that can't
 *  be opened: nothing was written, and the day must be read again. */
export function isJournalConflict(err: unknown): boolean {
  const e = err as { status?: unknown; detail?: unknown; isApiResponse?: unknown } | null;
  const d = e?.detail as { code?: unknown } | null | undefined;
  return (
    e?.status === 409 &&
    e.isApiResponse === true &&
    (d?.code === "journal_entry_conflict" || d?.code === "journal_entry_unreadable")
  );
}
