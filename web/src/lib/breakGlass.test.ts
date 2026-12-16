import { describe, expect, it } from "vitest";
import fixture from "../../../tests/fixtures/break_glass_live_link_v1.json";
import {
  BREAK_GLASS_END_LINK_CANCEL,
  BREAK_GLASS_END_LINK_CONFIRM,
  BREAK_GLASS_END_LINK_TITLE,
  breakGlassEndLinkBody,
  editEndsReleasedLink,
} from "./breakGlass";

// One fixture with Android `BreakGlassLiveLinkTest.kt`, iOS `BreakGlassLiveLinkTests.swift`
// and the server's `tests/test_break_glass_live_link_fixture.py`.
describe("break_glass_live_link_v1 fixture", () => {
  it("is version 1 with the dialog copy", () => {
    expect(fixture.version).toBe(1);
    expect(BREAK_GLASS_END_LINK_TITLE).toBe(fixture.copy.title);
    expect(BREAK_GLASS_END_LINK_CONFIRM).toBe(fixture.copy.confirm);
    expect(BREAK_GLASS_END_LINK_CANCEL).toBe(fixture.copy.cancel);
    for (const example of fixture.copy.body_examples) {
      expect(breakGlassEndLinkBody(example.family)).toBe(example.expected);
    }
  });

  it.each(fixture.cases.map((c) => [c.name, c] as const))("%s", (_name, c) => {
    expect(editEndsReleasedLink(c.live, c.current, c.next)).toBe(c.ends);
  });
});
