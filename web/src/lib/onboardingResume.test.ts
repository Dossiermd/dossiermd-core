import { afterEach, describe, expect, it, vi } from "vitest";
import { RESUME_KEY, clearResume, saveResume, takeResume } from "./onboardingResume";

const saved = [{ kind: "person" as const, id: "m1", label: "Person", href: "/people/m1" }];
const NOW = 1_800_000_000_000;

afterEach(() => {
  vi.restoreAllMocks();
  sessionStorage.clear();
});

describe("onboarding resume marker", () => {
  it("round-trips for the same user", () => {
    saveResume({ userId: "u1", step: "device", saved }, NOW);
    expect(takeResume("u1", NOW + 1000)).toEqual({ step: "device", saved });
  });
  it("stores kind, id and href only — never a label that could carry a health value", () => {
    saveResume(
      {
        userId: "u1",
        step: "device",
        saved: [
          { kind: "lab", id: "l1", label: "HbA1c 6.2 %", href: "/labs" },
          { kind: "medication", id: "s1", label: "Metformin 500 mg", href: "/supplements" },
        ],
      },
      NOW,
    );
    const raw = sessionStorage.getItem(RESUME_KEY)!;
    expect(raw).not.toContain("HbA1c");
    expect(raw).not.toContain("Metformin");
    expect(raw).not.toContain("label");
    expect(takeResume("u1", NOW)?.saved).toEqual([
      { kind: "lab", id: "l1", label: "Lab result", href: "/labs" },
      { kind: "medication", id: "s1", label: "Medication", href: "/supplements" },
    ]);
  });
  it("drops stored items of an unknown kind or with an off-site href", () => {
    sessionStorage.setItem(
      RESUME_KEY,
      JSON.stringify({
        userId: "u1",
        step: "device",
        at: NOW,
        saved: [
          { kind: "nope", href: "/x" },
          { kind: "lab", href: "https://evil.example" },
          { kind: "lab", id: "l1", href: "/labs" },
        ],
      }),
    );
    expect(takeResume("u1", NOW)?.saved).toEqual([{ kind: "lab", id: "l1", label: "Lab result", href: "/labs" }]);
  });
  it("ignores another user's marker", () => {
    saveResume({ userId: "u1", step: "device", saved }, NOW);
    expect(takeResume("u2", NOW)).toBeNull();
  });
  it("ignores a marker over an hour old, but keeps one just inside it", () => {
    saveResume({ userId: "u1", step: "device", saved }, NOW);
    expect(takeResume("u1", NOW + 61 * 60 * 1000)).toBeNull();
    expect(takeResume("u1", NOW + 59 * 60 * 1000)).not.toBeNull();
  });
  it("ignores malformed JSON and wrong shapes", () => {
    sessionStorage.setItem(RESUME_KEY, "{nope");
    expect(takeResume("u1", NOW)).toBeNull();
    sessionStorage.setItem(RESUME_KEY, JSON.stringify({ userId: "u1", step: 3, saved: [], at: NOW }));
    expect(takeResume("u1", NOW)).toBeNull();
  });
  it("clearResume empties it", () => {
    saveResume({ userId: "u1", step: "device", saved }, NOW);
    clearResume();
    expect(takeResume("u1", NOW)).toBeNull();
  });
  it("never throws when storage is blocked", () => {
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new Error("blocked");
    });
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new Error("blocked");
    });
    expect(() => saveResume({ userId: "u1", step: "x", saved: [] })).not.toThrow();
    expect(takeResume("u1")).toBeNull();
  });
});
