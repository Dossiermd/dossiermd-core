import { describe, expect, it } from "vitest";
import {
  contextualHistorySubject,
  familyHistoryBackLabel,
  familyHistoryPersonPath,
  familyHistoryReturnPath,
  personHistoryContext,
  rosterSelector,
} from "@/lib/familyHistoryNavigation";

// The family-history subject stays pinned in the URL; a relative opened from it carries
// the subject as a bounded, roster-validated context selector.
describe("family history navigation", () => {
  it("builds bounded contextual paths", () => {
    expect(familyHistoryPersonPath("tom", "alex")).toBe("/people/tom?historySubject=alex");
    expect(familyHistoryReturnPath("alex")).toBe("/family-history?member=alex");
    expect(contextualHistorySubject(new URLSearchParams("historySubject=alex"), ["alex", "tom"])).toBe("alex");
    expect(contextualHistorySubject(new URLSearchParams("historySubject=foreign"), ["alex"])).toBeNull();
    expect(
      contextualHistorySubject(new URLSearchParams("historySubject=alex&historySubject=tom"), ["alex", "tom"]),
    ).toBeNull();
  });

  it("refuses malformed selectors before membership", () => {
    expect(contextualHistorySubject(new URLSearchParams("historySubject=al%2Fex"), ["al/ex"])).toBeNull();
    expect(contextualHistorySubject(new URLSearchParams("historySubject="), [""])).toBeNull();
    expect(contextualHistorySubject(new URLSearchParams(""), ["alex"])).toBeNull();
  });

  it("tells an absent selector from an invalid one", () => {
    expect(rosterSelector(new URLSearchParams(""), "member", ["alex"])).toEqual({ state: "absent" });
    expect(rosterSelector(new URLSearchParams("member=alex"), "member", ["alex"])).toEqual({ state: "valid", id: "alex" });
    expect(rosterSelector(new URLSearchParams("member=bob"), "member", ["alex"])).toEqual({ state: "invalid" });
    expect(rosterSelector(new URLSearchParams("member=alex&member=alex"), "member", ["alex"])).toEqual({ state: "invalid" });
  });

  it("names the way back", () => {
    expect(familyHistoryBackLabel("Robin Doe")).toBe("Back to Robin Doe's family history");
  });
});

describe("personHistoryContext", () => {
  const q = (s: string) => new URLSearchParams(s);
  it("reads the pinned subject only on a contextual person route with both ids on the roster", () => {
    expect(personHistoryContext("/people/tom", q("historySubject=alex"), ["alex", "tom"]))
      .toEqual({ state: "valid", relativeId: "tom", subjectId: "alex" });
    expect(personHistoryContext("/people/tom", q(""), ["alex", "tom"])).toEqual({ state: "none" });
    expect(personHistoryContext("/family-history", q("historySubject=alex"), ["alex"])).toEqual({ state: "none" });
    expect(personHistoryContext("/people/tom", q("historySubject=alex"), [])).toEqual({ state: "unresolved" });
    expect(personHistoryContext("/people/ghost", q("historySubject=alex"), ["alex"])).toEqual({ state: "unresolved" });
  });
});
