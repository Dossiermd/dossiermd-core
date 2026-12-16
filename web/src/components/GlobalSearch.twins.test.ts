import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";

const source = (path: string) => readFileSync(resolve(process.cwd(), "..", path), "utf8");
const web = "web/src/components/GlobalSearch.tsx";
const android = "android/app/src/main/java/com/dossiermd/ui/SearchScreen.kt";
const ios = "ios/DossierMD/Screens/SearchScreen.swift";

describe("regimen search cross-client source contracts", () => {
  // Wiring guard, not a substitute for the owner's mounted Swift tests and Main Thread Checker.
  it.each([
    [ios, "repo.tokens"],
    ["ios/DossierMD/Screens/SupplementsScreen.swift", "vm.repo.tokens"],
  ])("delivers %s boundary changes on main and filters the token owner upstream", (path, owner) => {
    expect(source(path)).toContain(`publisher(for: TokenStore.sessionBoundaryChanged, object: ${owner}).receive(on: DispatchQueue.main)`);
  });

  it("keeps feature refreshes out of the Swift search state identity", () => {
    const identity = source(ios).split("\n").find(line => line.trim().startsWith(".id("));
    expect(identity).toContain("displayGeneration()");
    expect(identity).toContain("boundary");
    expect(identity).not.toContain("featureFlags");
  });

  it.each([
    "Couldn't open this item. Try again.",
    "This item is no longer available.",
    "This item is currently unavailable.",
    "Some results are not shown. Refine your search.",
    "Search includes document text and records available for processing. Your own private medications and supplements are included while this app is unlocked. Other private entries are excluded.",
  ])("keeps copy byte-identical: %s", copy => {
    for (const path of [web, android, ios]) expect(source(path), path).toContain(copy);
  });
});
