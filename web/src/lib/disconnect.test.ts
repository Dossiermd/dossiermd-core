import { expect, it } from "vitest";
import { keptNamesNote, linksNotKeptMessage } from "./disconnect";

// Same literals: Android ConnectionsScreenTest.kt ↔ iOS ConnectionScopeTests.swift.
it("says how many family links a kept family lost", () => {
  expect(linksNotKeptMessage(0)).toBeNull();
  expect(linksNotKeptMessage(1)).toBe("1 family link couldn't be kept. Check how the people in your tree are related.");
  expect(linksNotKeptMessage(3)).toBe("3 family links couldn't be kept. Check how the people in your tree are related.");
});

it("names the stand-in the server stores", () => {
  expect(keptNamesNote("Smith family")).toBe(
    'A name we can\'t read becomes "Relative from Smith family" until you change it.',
  );
});
