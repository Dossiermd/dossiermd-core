import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import { SETTINGS_SECTIONS, settingsSectionForArg } from "./settingsSections";

const fixture = JSON.parse(readFileSync(resolve(
  dirname(fileURLToPath(import.meta.url)), "../../../tests/fixtures/settings_navigation_v1.json",
), "utf8")) as { sections: { id: string; label: string }[] };

// Twins: Android TwinLogicTest.kt ↔ iOS TwinLogicTests.swift.
describe("Settings section policy", () => {
  it("pins all ten ordered section IDs and labels", () => {
    expect(SETTINGS_SECTIONS).toEqual(fixture.sections);
    expect(SETTINGS_SECTIONS).toHaveLength(10);
    for (const section of fixture.sections) {
      expect(settingsSectionForArg(section.id)).toBe(section.id);
    }
  });

  it("preserves the legacy Email-in section alias", () => {
    expect(settingsSectionForArg("email-in")).toBe("notifications");
    expect(settingsSectionForArg("features")).toBe("features");
  });

  it.each([null, "", "../../security", "#profile", "Profile", " profile", "future-section"])(
    "leaves unknown argument %s at the section index",
    (value) => expect(settingsSectionForArg(value)).toBeNull(),
  );
});
