import { describe, expect, it } from "vitest";
import {
  addDaysIso,
  averageMood,
  canReadJournal,
  canSetJournalVisibility,
  draftKey,
  type JournalDraft,
  draftWorthRestoring,
  isJournalAuthor,
  type EntryFactors,
  moodColor,
  moodEmoji,
  moodInsights,
  moodLabel,
  journalQuestion,
  promptForDate,
  PROMPTS,
  streakDays,
} from "./journal";

// Twin of Android ui/JournalScreen.kt / iOS JournalScreen.swift — keep these cases in sync.

describe("mood scale", () => {
  it("maps ratings to emoji/label and null through", () => {
    expect(moodEmoji(1)).toBe("😞");
    expect(moodEmoji(5)).toBe("😄");
    expect(moodEmoji(null)).toBeNull();
    expect(moodLabel(3)).toBe("Okay");
    expect(moodLabel(undefined)).toBeNull();
    expect(moodColor(1)).toMatch(/^#/);
    expect(moodColor(null)).toBeNull();
  });
});

describe("promptForDate", () => {
  it("is stable within a day and stays in range", () => {
    expect(promptForDate("2026-07-27")).toBe(promptForDate("2026-07-27"));
    expect(PROMPTS).toContain(promptForDate("2026-01-01"));
    expect(PROMPTS).toContain(promptForDate("2026-12-31"));
  });
  it("rotates across days", () => {
    const a = promptForDate("2026-07-01");
    const b = promptForDate("2026-07-02");
    expect(a).not.toBe(b);
  });
  it("names the person a caregiver writes for, and never says your", () => {
    expect(promptForDate("2026-01-12")).toBe("How did your body feel today?");
    expect(promptForDate("2026-01-12", "Nicole")).toBe("How did Nicole's body feel today?");
    expect(journalQuestion(null)).toBe("How was your day?");
    expect(journalQuestion("Nicole")).toBe("How was Nicole's day?");
    const about = PROMPTS.map((_, i) => promptForDate(`2026-01-${10 + i}`, "Nicole"));
    expect(about.filter((p) => /\byour\b/i.test(p))).toEqual([]);
  });
});

describe("date + streak helpers", () => {
  it("adds days across month boundaries", () => {
    expect(addDaysIso("2026-01-31", 1)).toBe("2026-02-01");
    expect(addDaysIso("2026-03-01", -1)).toBe("2026-02-28");
  });
  it("counts the consecutive run ending today", () => {
    const logged = new Set(["2026-07-27", "2026-07-26", "2026-07-25", "2026-07-23"]);
    expect(streakDays(logged, "2026-07-27")).toBe(3);
  });
  it("still counts a streak ending yesterday when today is unwritten", () => {
    const logged = new Set(["2026-07-26", "2026-07-25"]);
    expect(streakDays(logged, "2026-07-27")).toBe(2);
  });
  it("is zero with a two-day gap", () => {
    expect(streakDays(new Set(["2026-07-24"]), "2026-07-27")).toBe(0);
  });
});

describe("averageMood", () => {
  it("ignores unrated entries", () => {
    expect(averageMood([4, null, 2, undefined])).toBe(3);
    expect(averageMood([null, undefined])).toBeNull();
  });
});

describe("moodInsights", () => {
  const tag = (label: string) => ({ key: `tag:${label}`, label, kind: "tag" as const });

  it("returns nothing below the min-n floor", () => {
    const entries: EntryFactors[] = [
      { mood: 2, factors: [tag("headache")] },
      { mood: 4, factors: [] },
    ];
    expect(moodInsights(entries)).toEqual([]);
  });

  it("finds a factor that weighs mood down, guarding both sides by n", () => {
    // 3 headache days (low mood) + 3 clear days (high mood) → headache drags mood down.
    const entries: EntryFactors[] = [
      { mood: 2, factors: [tag("headache")] },
      { mood: 1, factors: [tag("headache")] },
      { mood: 2, factors: [tag("headache")] },
      { mood: 5, factors: [tag("exercise")] },
      { mood: 4, factors: [tag("exercise")] },
      { mood: 5, factors: [tag("exercise")] },
    ];
    const impacts = moodInsights(entries);
    const headache = impacts.find((i) => i.label === "headache");
    expect(headache).toBeDefined();
    expect(headache!.daysWith).toBe(3);
    expect(headache!.delta).toBeLessThan(0); // days with headache are worse
    const exercise = impacts.find((i) => i.label === "exercise");
    expect(exercise!.delta).toBeGreaterThan(0);
    // Strongest effect is listed first.
    expect(Math.abs(impacts[0].delta)).toBeGreaterThanOrEqual(Math.abs(impacts[1].delta));
  });

  // A DERIVED factor is one the app worked out rather than the person tagging it — the short
  // night behind a journal day. It flows through the same comparison as a hand-typed tag, so
  // "does sleep affect my mood?" is answerable without asking anyone to log it twice.
  it("compares a derived factor alongside hand-entered ones", () => {
    const shortNight = { key: "sleep:short", label: "A short night's sleep", kind: "derived" as const };
    const entries: EntryFactors[] = [
      { mood: 2, factors: [shortNight] },
      { mood: 1, factors: [shortNight] },
      { mood: 2, factors: [shortNight, tag("headache")] },
      { mood: 5, factors: [] },
      { mood: 4, factors: [] },
      { mood: 5, factors: [] },
    ];
    const impact = moodInsights(entries).find((i) => i.key === "sleep:short");
    expect(impact).toBeDefined();
    expect(impact!.kind).toBe("derived");
    expect(impact!.daysWith).toBe(3);
    expect(impact!.delta).toBeLessThan(0); // short nights ride with harder days
  });

  it("counts a repeated factor once per day", () => {
    const dup = { key: "tag:pain", label: "pain", kind: "tag" as const };
    const entries: EntryFactors[] = [
      { mood: 2, factors: [dup, dup] },
      { mood: 2, factors: [dup] },
      { mood: 2, factors: [dup] },
      { mood: 4, factors: [] },
      { mood: 4, factors: [] },
      { mood: 4, factors: [] },
    ];
    const pain = moodInsights(entries).find((i) => i.label === "pain")!;
    expect(pain.daysWith).toBe(3);
  });
});

// --- visibility rules ------------------------------
// These mirror the server's require_journal_access; if they drift, the UI either hides a
// control the API would allow or offers one it would refuse with a 403.

describe("journal visibility", () => {
  const ME = "user-1";
  const author = { user_id: ME, journal_visibility: "private" as const };
  const otherPrivate = { user_id: "user-2", journal_visibility: "private" as const };
  const otherShared = { user_id: "user-2", journal_visibility: "family" as const };
  const unclaimed = { user_id: null, journal_visibility: "private" as const };

  it("identifies the author", () => {
    expect(isJournalAuthor(author, ME)).toBe(true);
    expect(isJournalAuthor(otherPrivate, ME)).toBe(false);
    expect(isJournalAuthor(unclaimed, ME)).toBe(false);
    expect(isJournalAuthor(author, null)).toBe(false);
  });

  it("lets the author read their own journal whatever the visibility", () => {
    expect(canReadJournal(author, ME, true)).toBe(true);
    expect(canReadJournal({ ...author, journal_visibility: "family" }, ME, true)).toBe(true);
    // …even as a read-only viewer: reading your own diary is not a write.
    expect(canReadJournal(author, ME, false)).toBe(true);
  });

  it("hides another adult's private journal from everyone", () => {
    expect(canReadJournal(otherPrivate, ME, true)).toBe(false);
    expect(canReadJournal(otherPrivate, ME, false)).toBe(false);
  });

  it("reveals another adult's journal only once they share it", () => {
    expect(canReadJournal(otherShared, ME, true)).toBe(true);
    expect(canReadJournal(otherShared, ME, false)).toBe(true);
  });

  it("lets a caregiver — but not a viewer — read an unclaimed person's journal", () => {
    expect(canReadJournal(unclaimed, ME, true)).toBe(true);
    expect(canReadJournal(unclaimed, ME, false)).toBe(false);
  });

  it("offers the sharing switch only to the author or an unclaimed person's caregiver", () => {
    expect(canSetJournalVisibility(author, ME, true)).toBe(true);
    expect(canSetJournalVisibility(unclaimed, ME, true)).toBe(true);
    // reading a shared journal must not let you re-share it
    expect(canSetJournalVisibility(otherShared, ME, true)).toBe(false);
    expect(canSetJournalVisibility(otherPrivate, ME, true)).toBe(false);
    // a read-only viewer never gets the switch
    expect(canSetJournalVisibility(author, ME, false)).toBe(false);
  });

  // Once the author's login is detached (removed, moved out, account closed) the
  // server seals the journal — NOBODY may open it, not even the caregiver who could read an
  // unclaimed person's journal. Looking at user_id alone made it read as caregiver-readable.
  it("treats a sealed journal as closed to everyone, even the caregiver", () => {
    const sealed = { user_id: null, journal_sealed: true, journal_visibility: "family" as const };
    expect(canReadJournal(sealed, ME, true)).toBe(false);
    expect(canSetJournalVisibility(sealed, ME, true)).toBe(false);
    // A DIFFERENT login now linked to the person is not the author either.
    expect(isJournalAuthor({ user_id: ME, journal_sealed: true }, ME)).toBe(false);
    // …while an unsealed, never-claimed person stays the caregiver's record.
    expect(canReadJournal({ ...unclaimed, journal_sealed: false }, ME, true)).toBe(true);
  });
});


// --- unsaved-draft rescue --------------------------
// Typing an entry and navigating away used to destroy it silently.

describe("journal drafts", () => {
  const d = (over: Partial<JournalDraft> = {}): JournalDraft => ({
    text: "",
    mood: null,
    tags: [],
    conditions: [],
    ...over,
  });

  it("keys a draft per person AND per day", () => {
    expect(draftKey("u1", "m1", "2026-08-24")).toBe("journal-draft:u1:m1:2026-08-24");
    expect(draftKey("u1", "m1", "2026-08-24")).not.toBe(draftKey("u1", "m2", "2026-08-24"));
    expect(draftKey("u1", "m1", "2026-08-24")).not.toBe(draftKey("u1", "m1", "2026-08-25"));
  });

  it("does not offer an empty or whitespace-only draft", () => {
    expect(draftWorthRestoring(d(), null)).toBe(false);
    expect(draftWorthRestoring(d({ text: "   " }), null)).toBe(false);
    expect(draftWorthRestoring(null, null)).toBe(false);
  });

  it("offers a draft when nothing is saved for that day yet", () => {
    expect(draftWorthRestoring(d({ text: "half a thought" }), null)).toBe(true);
    expect(draftWorthRestoring(d({ mood: 4 }), null)).toBe(true);
    expect(draftWorthRestoring(d({ tags: ["poor sleep"] }), null)).toBe(true);
  });

  it("stays quiet when the draft matches what is already saved", () => {
    const saved = d({ text: "the same words", mood: 3, tags: ["a", "b"] });
    expect(draftWorthRestoring({ ...saved }, saved)).toBe(false);
    // tag ORDER is not a difference
    expect(draftWorthRestoring(d({ ...saved, tags: ["b", "a"] }), saved)).toBe(false);
  });

  it("offers the draft when it diverges from the saved entry in any field", () => {
    const saved = d({ text: "saved", mood: 3, tags: ["a"] });
    expect(draftWorthRestoring(d({ ...saved, text: "edited" }), saved)).toBe(true);
    expect(draftWorthRestoring(d({ ...saved, mood: 5 }), saved)).toBe(true);
    expect(draftWorthRestoring(d({ ...saved, tags: ["a", "b"] }), saved)).toBe(true);
    expect(draftWorthRestoring(d({ ...saved, conditions: ["rec-1"] }), saved)).toBe(true);
  });
});
