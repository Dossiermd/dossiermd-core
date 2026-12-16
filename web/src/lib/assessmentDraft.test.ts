import { browserSession } from "./browserSession";
import { afterEach, describe, expect, it } from "vitest";
import { clearDraft, draftKey, loadDraft, saveDraft } from "./assessmentDraft";
import type { QuestionnaireDef } from "./types";

const DEF = {
  key: "phq9",
  questions: [
    {
      id: "q1",
      text: "Item 1",
      options: [
        { label: "Not at all", value: 0 },
        { label: "Several days", value: 1 },
      ],
      input: "options",
      count_min: 0,
      count_max: 0,
    },
    {
      id: "q2",
      text: "Item 2",
      options: [
        { label: "Not at all", value: 0 },
        { label: "Several days", value: 1 },
      ],
      input: "options",
      count_min: 0,
      count_max: 0,
    },
    { id: "d1", text: "Days", options: [], input: "count", count_min: 0, count_max: 90 },
  ],
} as unknown as QuestionnaireDef;

const draft = {
  answers: { q1: 1, d1: 45 },
  countRaw: { d1: "45" },
  takenOn: "2026-08-01",
  notes: "hello",
};

afterEach(() => sessionStorage.clear());

describe("assessment drafts", () => {
  it("round-trips a partially answered form", () => {
    saveDraft("mem_1", "phq9", draft, browserSession.identity());
    expect(loadDraft("mem_1", "phq9", DEF)).toEqual(draft);
  });

  it("lives in sessionStorage, not localStorage", () => {
    // A half-answered PHQ-9 is Tier-1-grade content: it must not outlive the tab.
    saveDraft("mem_1", "phq9", draft, browserSession.identity());
    expect(sessionStorage.getItem(draftKey("mem_1", "phq9"))).toBeTruthy();
    expect(localStorage.getItem(draftKey("mem_1", "phq9"))).toBeNull();
  });

  it("keys per person and per instrument", () => {
    saveDraft("mem_1", "phq9", draft, browserSession.identity());
    expect(loadDraft("mem_2", "phq9", DEF)).toBeNull();
    expect(loadDraft("mem_1", "gad7", DEF)).toBeNull();
  });

  it("stores nothing when nothing has been answered", () => {
    saveDraft("mem_1", "phq9", { ...draft, answers: {} }, browserSession.identity());
    expect(sessionStorage.getItem(draftKey("mem_1", "phq9"))).toBeNull();
  });

  it("clears an existing draft when the form is emptied", () => {
    saveDraft("mem_1", "phq9", draft, browserSession.identity());
    saveDraft("mem_1", "phq9", { ...draft, answers: {} }, browserSession.identity());
    expect(loadDraft("mem_1", "phq9", DEF)).toBeNull();
  });

  it("is cleared explicitly (after a save, or a confirmed discard)", () => {
    saveDraft("mem_1", "phq9", draft, browserSession.identity());
    clearDraft("mem_1", "phq9");
    expect(loadDraft("mem_1", "phq9", DEF)).toBeNull();
  });

  it("drops answers the instrument no longer has", () => {
    // A catalog edit must never resurrect an answer that would score differently or 422.
    saveDraft("mem_1", "phq9", { ...draft, answers: { q1: 1, qGONE: 3 } }, browserSession.identity());
    expect(loadDraft("mem_1", "phq9", DEF)?.answers).toEqual({ q1: 1 });
  });

  it("drops an option value that is no longer valid", () => {
    saveDraft("mem_1", "phq9", { ...draft, answers: { q1: 1, q2: 99 } }, browserSession.identity());
    expect(loadDraft("mem_1", "phq9", DEF)?.answers).toEqual({ q1: 1 });
  });

  it("drops a count answer outside its bounds", () => {
    saveDraft("mem_1", "phq9", { ...draft, answers: { q1: 1, d1: 500 } }, browserSession.identity());
    expect(loadDraft("mem_1", "phq9", DEF)?.answers).toEqual({ q1: 1 });
  });

  it("returns null (and cleans up) when nothing survives validation", () => {
    saveDraft("mem_1", "phq9", { ...draft, answers: { qGONE: 3 } }, browserSession.identity());
    expect(loadDraft("mem_1", "phq9", DEF)).toBeNull();
    expect(sessionStorage.getItem(draftKey("mem_1", "phq9"))).toBeNull();
  });

  it("survives corrupt storage instead of breaking the form", () => {
    sessionStorage.setItem(draftKey("mem_1", "phq9"), "{not json");
    expect(loadDraft("mem_1", "phq9", DEF)).toBeNull();
    sessionStorage.setItem(draftKey("mem_1", "phq9"), '"a string"');
    expect(loadDraft("mem_1", "phq9", DEF)).toBeNull();
    sessionStorage.setItem(draftKey("mem_1", "phq9"), "null");
    expect(loadDraft("mem_1", "phq9", DEF)).toBeNull();
  });
});

it("refuses a stale mounted writer after a session boundary, including an empty-answer deletion", async () => {
  const { browserSession } = await import("./browserSession");
  const owner = browserSession.identity();
  const { clearTokens } = await import("./api");
  clearTokens();
  const draft = { answers: { q1: 2 }, countRaw: {}, takenOn: "2026-10-18", notes: "PHI-sentinel" };
  saveDraft("m1", "phq9", draft, owner);
  expect(sessionStorage.getItem(draftKey("m1", "phq9"))).toBeNull();
  sessionStorage.setItem(draftKey("m1", "phq9"), "new-owner");
  saveDraft("m1", "phq9", { ...draft, answers: {} }, owner);
  expect(sessionStorage.getItem(draftKey("m1", "phq9"))).toBe("new-owner");
});
