import { describe, expect, it } from "vitest";
import { recapGroups, type RecapItem } from "./onboardingRecap";

const item = (kind: RecapItem["kind"], label: string): RecapItem => ({ kind, label, href: "/x" });

describe("recapGroups", () => {
  it("is empty for no items", () => {
    expect(recapGroups([])).toEqual([]);
  });
  it("groups by kind in a fixed order, keeping the order within a group", () => {
    const groups = recapGroups([
      item("document", "Letter"),
      item("person", "Jamie"),
      item("document", "Scan"),
      item("record", "Asthma"),
    ]);
    expect(groups.map((g) => g.title)).toEqual(["People", "Health records", "Documents"]);
    expect(groups[2].items.map((i) => i.label)).toEqual(["Letter", "Scan"]);
  });
});
