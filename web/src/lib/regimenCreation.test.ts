import { describe, expect, it } from "vitest";
import {
  candidateAmount,
  candidateCourse,
  candidateTitle,
  confirmingDuplicate,
  courseLength,
  duplicateReview,
  isDuplicateRefusal,
  parseCourseDays,
  regimenDose,
  restartedCourseEnd,
  savedRegimenEntry,
  sendRegimen,
} from "./regimenCreation";

// TWIN: Android RegimenCreationTest.kt ↔ iOS RegimenCreationTests.swift — the same literal vectors.
describe("regimenDose", () => {
  it.each([
    ["2,5", " mg ", false, { dose: 2.5, dose_unit: "mg" }],
    ["0.0001", "drops", false, { dose: 0.0001, dose_unit: "drops" }],
    ["", "", true, { dose: null, dose_unit: null }],
    ["", "", false, null],
    ["5", "", false, null],
    ["", "mg", false, null],
    ["0", "mg", false, null],
    ["-1", "mg", false, null],
    ["1e3", "mg", false, null],
    ["NaN", "mg", false, null],
  ] as const)("(%j, %j, %j)", (amount, unit, unknown, expected) => {
    expect(regimenDose(amount, unit, unknown)).toEqual(expected);
  });
});

describe("parseCourseDays", () => {
  it.each([
    ["7", 7], [" 14 ", 14], ["1", 1], ["9999", 9999],
    ["", null], ["0", null], ["-1", null], ["+7", null], ["7.5", null], ["1e1", null],
    ["10000", null], ["٧", null], ["seven", null],
  ] as const)("%j", (raw, expected) => {
    expect(parseCourseDays(raw)).toBe(expected);
  });
});

describe("a course started again", () => {
  it.each([
    ["2026-06-01", "2026-06-07", "7"], ["2026-06-01", "2026-06-01", "1"], ["2026-02-27", "2026-03-01", "3"],
    ["2026-06-01", "2026-05-31", ""], [null, "2026-06-07", ""], ["2026-06-01", null, ""],
  ] as const)("lasted from %j to %j: %j days", (started, ended, days) => {
    expect(courseLength(started, ended)).toBe(days);
  });

  it.each([
    ["2026-06-01", "2026-12-28", 7, "2027-01-03"], [null, "2026-12-28", 1, "2026-12-28"],
    ["2027-01-10", "2026-12-28", 7, "2027-01-16"], // its planned start is still ahead
  ] as const)("first started %j, on %j, for %j days", (startedOn, today, days, end) => {
    expect(restartedCourseEnd(startedOn, today, days)).toBe(end);
  });
});

// TWIN: Android RegimenCreationTest.kt / iOS RegimenCreationTests.swift, the same bodies.
describe("duplicate review", () => {
  const ramipril = { id: "s1", member_id: "m1", kind: "medication", name: "Ramipril", dose: 5, dose_unit: "mg",
    is_course: false, started_on: "2026-01-02", ended_on: null };
  const sent = { member_id: "m1", kind: "medication" };
  const refusal = (code: string, patch: object = {}, isApiResponse = true, status = 409) => ({ status, isApiResponse,
    detail: { code, message: "Review the current regimen entries before continuing.", ...sent, candidates: [ramipril], review_version: "v1", ...patch } });

  it("reads the review from DossierMD's own 409", () => {
    expect(duplicateReview(refusal("regimen_duplicate_review_required"), sent)).toEqual({
      changed: false, ...sent, candidates: [ramipril], review_version: "v1" });
    expect(duplicateReview(refusal("regimen_duplicate_review_changed"), sent)?.changed).toBe(true);
  });

  it.each([
    ["another code", refusal("regimen_intent_changed")],
    ["another status", refusal("regimen_duplicate_review_required", {}, true, 422)],
    ["a proxy's page", refusal("regimen_duplicate_review_required", {}, false)],
    ["another person", refusal("regimen_duplicate_review_required", { member_id: "m2" })],
    ["another kind", refusal("regimen_duplicate_review_required", { kind: "supplement" })],
    ["no version to confirm with", refusal("regimen_duplicate_review_required", { review_version: null, candidates: [] })],
    ["no answer", new Error("offline")],
  ])("asks for nothing on %s", (_name, error) => {
    expect(duplicateReview(error, sent)).toBeNull();
  });

  it("knows the refusal even without a review, and the entry an attempt already made", () => {
    expect(isDuplicateRefusal(refusal("regimen_duplicate_review_required", { review_version: null }))).toBe(true);
    expect(isDuplicateRefusal(refusal("regimen_intent_changed"))).toBe(false);
    expect(savedRegimenEntry(refusal("regimen_intent_changed", { resource_id: "s9" }))).toEqual({ id: "s9", member_id: "m1" });
    expect(savedRegimenEntry(refusal("regimen_duplicate_review_required"))).toBeNull();
  });

  it("adds and removes the confirmation, and nothing else", () => {
    const review = duplicateReview(refusal("regimen_duplicate_review_required"), sent)!;
    const confirmed = confirmingDuplicate({ name: "Ramipril" }, review);
    expect(confirmed).toEqual({ name: "Ramipril", confirm_duplicate: true, review_version: "v1" });
    expect(confirmingDuplicate(confirmed, null)).toEqual({ name: "Ramipril" });
  });

  it("sends once more without the confirmation only when no entry is left to review", async () => {
    const confirmed = { name: "Ramipril", confirm_duplicate: true, review_version: "v1" };
    const bodies: object[] = [];
    const answer = (error: unknown) => async (body: object) => {
      bodies.push(body);
      if (bodies.length === 1) throw error;
      return "saved";
    };
    await expect(sendRegimen(confirmed, answer(refusal("regimen_duplicate_review_changed", { candidates: [] })))).resolves.toBe("saved");
    expect(bodies).toEqual([confirmed, { name: "Ramipril" }]);
    bodies.length = 0;
    const changed = refusal("regimen_duplicate_review_changed");
    await expect(sendRegimen(confirmed, answer(changed))).rejects.toBe(changed);
    expect(bodies).toHaveLength(1);
  });

  it("names an unknown amount, never a zero", () => {
    expect(candidateAmount(ramipril)).toBe("5 mg");
    for (const [dose, dose_unit] of [[null, null], [0, "mg"], [5, null], [null, "mg"]] as const) {
      expect(candidateAmount({ dose, dose_unit })).toBe("Dose not known");
    }
    expect(candidateTitle(ramipril)).toBe("Ramipril 5 mg");
    expect(candidateTitle({ ...ramipril, dose: null, dose_unit: null })).toBe("Ramipril");
  });

  it("dates a course only", () => {
    const f = (iso: string) => `<${iso}>`;
    expect(candidateCourse(ramipril, f)).toBeNull();
    expect(candidateCourse({ ...ramipril, is_course: true, ended_on: "2026-01-08" }, f)).toBe("Course, <2026-01-02> to <2026-01-08>");
    expect(candidateCourse({ ...ramipril, is_course: true }, f)).toBe("Course from <2026-01-02>");
    expect(candidateCourse({ ...ramipril, is_course: true, started_on: null }, f)).toBe("Course");
  });
});
