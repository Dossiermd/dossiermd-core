import { describe, expect, it } from "vitest";
import type { SearchHit } from "@/lib/types";
import { searchHitTarget } from "./GlobalSearch";

describe("searchHitTarget", () => {
  it.each([["medication", "/medications"], ["supplement", "/supplements"]])(
    "opens exact %s identity", (regimen_kind, page) => {
      const hit = { kind: "supplement", id: "item/2", member_id: "person/2",
        title: "Same name", regimen_kind } as SearchHit;
      expect(searchHitTarget(hit, () => true)).toBe(`${page}/person%2F2?item=item%2F2`);
      expect(searchHitTarget(hit, () => false)).toBeNull();
      expect(searchHitTarget({ ...hit, member_id: null }, () => true)).toBeNull();
    },
  );
  it.each([undefined, null, "custom"])("requires lookup for legacy kind %s", regimen_kind => {
    expect(searchHitTarget({kind: "supplement", id: "old", title: "Fixture",
      member_id: "p2", regimen_kind} as SearchHit, () => true)).toBeNull();
  });
  it("deep-links event results to the selected event", () => {
    const hit = { id: "event/2", kind: "event", title: "Check-up" } as SearchHit;
    expect(searchHitTarget(hit, () => true)).toBe("/calendar/event%2F2");
  });
});
