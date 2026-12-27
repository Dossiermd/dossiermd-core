import { describe, expect, it } from "vitest";
import { ONBOARDING_KEYS, onboardingStatus } from "./onboarding";

describe("onboardingStatus", () => {
  it("returns undefined for a null/undefined user or an unset key", () => {
    expect(onboardingStatus(null, "welcome")).toBeUndefined();
    expect(onboardingStatus(undefined, "welcome")).toBeUndefined();
    expect(onboardingStatus({ onboarding: {} }, "welcome")).toBeUndefined();
  });

  it("resolves the stored done/skipped values", () => {
    expect(onboardingStatus({ onboarding: { welcome: "done" } }, "welcome")).toBe("done");
    expect(onboardingStatus({ onboarding: { nutrition: "skipped" } }, "nutrition")).toBe("skipped");
  });

  it("ignores anything that isn't a persisted status", () => {
    expect(onboardingStatus({ onboarding: { welcome: "in_progress" } }, "welcome")).toBeUndefined();
  });

  it("exposes the twelve canonical onboarding keys", () => {
    expect(ONBOARDING_KEYS).toHaveLength(12);
    expect(ONBOARDING_KEYS).toEqual([
      "welcome",
      "nutrition",
      "medications",
      "supplements",
      "measurements",
      "people",
      "records",
      "immunizations",
      "hubs",
      "mfa_prompt",
      "first_steps",
      "health_prompt",
    ]);
  });
});
