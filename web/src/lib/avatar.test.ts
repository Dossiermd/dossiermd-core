import { describe, expect, it } from "vitest";
import { generatedAvatar, initials } from "./avatar";
import { initials as utilsInitials } from "./utils";

// Twins: Android ui/MemberAvatar.kt initials/avatarHue ↔ iOS UI/MemberAvatar.swift. Same vectors
// in TwinLogicTest.kt / TwinLogicTests.swift.
describe("provider initials", () => {
  it.each([
    ["Dr Alice Brown", "AB"],
    ["Dr. Alice Brown", "AB"],
    ["pRoF. DR. Élodie Noël", "ÉN"],
    ["Prof Dr Alice Brown", "AB"],
    ["  Dr.\tAlice   Brown  ", "AB"],
    ["Drummer Alice", "DA"],
    ["Dr Alice Brown-Smith Jr", "AB"],
    ["Dr\u00a0Alice\u00a0Brown", "AB"],
    ["Dr", "?"],
    ["Prof. Dr.", "?"],
    ["", "?"],
    ["  ", "?"],
  ])("provider %j has initials %s", (name, expected) => {
    expect(initials(name, { provider: true })).toBe(expected);
  });

  it("keeps the ordinary person behaviour, including web's blank for an empty name", () => {
    expect(initials("Dr Alice Brown")).toBe("DA");
    expect(initials("ada lovelace byron")).toBe("AL");
    expect(initials("")).toBe("");
    expect(utilsInitials).toBe(initials);
  });

  it("does not strip the title from the colour seed", () => {
    expect(generatedAvatar("Dr Alice Brown")).toEqual({
      from: "hsl(16, 48%, 64%)",
      to: "hsl(16, 46%, 49%)",
      fg: "hsl(16, 55%, 23%)",
    });
    expect(generatedAvatar("Dr. Alice Brown").from).toBe("hsl(288, 48%, 64%)");
    expect(generatedAvatar("Prof. Élodie Noël").from).toBe("hsl(152, 48%, 64%)");
  });

  it("pins the existing literal hues (UTF-16 hash, supplementary plane included)", () => {
    const hue = (name: string) => Number(/hsl\((\d+)/.exec(generatedAvatar(name).from)![1]);
    expect(hue("Ada Lovelace")).toBe(38);
    expect(hue("Grace Hopper")).toBe(288);
    expect(hue("Alan Turing")).toBe(210);
    expect(hue("Katherine Johnson")).toBe(174);
    expect(hue("Ada 😀 Lovelace")).toBe(SUPPLEMENTARY_HUE);
  });
});

// Computed once from the frozen UTF-16 algorithm; the native twins pin the same literal.
const SUPPLEMENTARY_HUE = 288;
