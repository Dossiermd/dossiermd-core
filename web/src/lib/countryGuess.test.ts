import { describe, expect, it } from "vitest";
import { guessCountryCode } from "./countryGuess";

// A stand-in for the browser's CLDR region→timezone data.
const TZ_BY_REGION: Record<string, string[]> = {
  GB: ["Europe/London"],
  DE: ["Europe/Berlin", "Europe/Busingen"],
  US: ["America/New_York", "America/Chicago", "America/Los_Angeles"],
  FR: ["Europe/Paris"],
};
const timeZonesFor = (region: string) => TZ_BY_REGION[region];

describe("guessCountryCode", () => {
  it("resolves the country from the device timezone", () => {
    expect(guessCountryCode({ timeZone: "Europe/Berlin", timeZonesFor })).toBe("DE");
    expect(guessCountryCode({ timeZone: "America/Chicago", timeZonesFor })).toBe("US");
  });

  it("matches the timezone case-insensitively", () => {
    expect(guessCountryCode({ timeZone: "europe/london", timeZonesFor })).toBe("GB");
  });

  it("prefers the timezone over the language when they disagree", () => {
    // An American living in Berlin: en-US language, Europe/Berlin clock. Where someone IS
    // is the better guess than what language they read, and it is what the gate asks about.
    expect(guessCountryCode({ timeZone: "Europe/Berlin", language: "en-US", timeZonesFor })).toBe(
      "DE",
    );
  });

  it("falls back to the language region when the timezone is unknown", () => {
    expect(guessCountryCode({ timeZone: "Mars/Olympus", language: "en-GB", timeZonesFor })).toBe(
      "GB",
    );
  });

  it("returns undefined rather than guessing when nothing resolves", () => {
    expect(guessCountryCode({ timeZone: "Mars/Olympus", language: "", timeZonesFor })).toBeUndefined();
    expect(guessCountryCode({ timeZone: "", language: "", timeZonesFor })).toBeUndefined();
  });

  it("never returns a code outside the ISO list the picker offers", () => {
    // A region the browser knows but our picker does not must not be pre-filled — the value
    // would fail the server's validation and the user could not see why.
    expect(
      guessCountryCode({ timeZone: "", language: "en-ZZ", timeZonesFor }),
    ).toBeUndefined();
  });

  it("survives a browser with no locale-info support", () => {
    expect(guessCountryCode({ timeZone: "Europe/Berlin", language: "de-DE", timeZonesFor: undefined }))
      .toBe("DE");
  });
});
