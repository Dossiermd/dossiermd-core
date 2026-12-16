import { describe, expect, it } from "vitest";
import {
  explanationReasonCopy,
  hasPrimarySelection,
  isExplanationSourceResource,
  pollInterval,
  recordExplanationKey,
} from "./recordExplanations";

describe("record explanation state helpers", () => {
  it("keeps family, source set and selected blocks in cache identity", () => {
    expect(
      recordExplanationKey(
        "family-b",
        { kind: "document", id: "doc-2" },
        [{ kind: "record", id: "record-1" }],
        ["page:4", "page:2"],
      ),
    ).toEqual([
      "record-explanations",
      "family-b",
      "document:doc-2",
      "record:record-1",
      "page:2",
      "page:4",
    ]);
  });

  it("requires selected evidence from the primary record", () => {
    expect(hasPrimarySelection(["related:title"], ["primary:title"])).toBe(false);
    expect(hasPrimarySelection(["related:title", "primary:title"], ["primary:title"])).toBe(true);
  });

  it("polls every two seconds then backs off after thirty seconds", () => {
    expect(pollInterval("queued", 0, true, true)).toBe(2_000);
    expect(pollInterval("working", 30_000, true, true)).toBe(10_000);
    expect(pollInterval("ready", 0, true, true)).toBe(false);
    expect(pollInterval("queued", 0, false, true)).toBe(false);
    expect(pollInterval("queued", 0, true, false)).toBe(false);
  });

  it("uses neutral copy for a temporarily unavailable saved result", () => {
    expect(explanationReasonCopy("provider_unavailable")).toContain("temporarily unavailable");
    expect(explanationReasonCopy("invalid_model_output")).not.toContain("temporarily unavailable");
  });

  it("recognises every realtime source resource that invalidates derived results", () => {
    expect(["records", "documents", "lab-panels", "supplements"].every(isExplanationSourceResource)).toBe(true);
    expect(isExplanationSourceResource("measurements")).toBe(false);
    expect(isExplanationSourceResource("record-explanations")).toBe(false);
  });
});

it("separates ordinary and comparison selection identity", () => {
  const ref = { kind: "record" as const, id: "one" };
  expect(recordExplanationKey("fam", ref, [ref], ["a"], true)).not.toEqual(recordExplanationKey("fam", ref, [ref], ["a"]));
});
