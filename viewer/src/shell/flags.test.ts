import { describe, expect, it } from "vitest";
import type { ViewerContext } from "~/data/contract";
import { composeFlags, flagKeys } from "./flags";

function context(overrides: Partial<ViewerContext> = {}): ViewerContext {
  return {
    version: 1,
    captured_at: "2026-07-21T09:15:00+00:00",
    user: {
      display_name: "Maya Rivera",
      role: "owner",
      unit_system: "metric",
      timezone: "Europe/Zurich",
      temperature_unit: "c",
      country: "CH",
    },
    flags: {},
    hidden_features: [],
    favorite_hubs: [],
    usage: { members_used: 2, member_seats: 5, users_used: 1, user_seats: 1 },
    family_settings: {
      nutrition_units: "metric",
      preferred_taxonomy: "icd10",
      hide_past_reminders: false,
    },
    ...overrides,
  };
}

const KEYS = ["cycle", "labs", "travel", "documents"];

describe("composeFlags", () => {
  it("shows everything when the archive carries no context", () => {
    const { flag, hiddenKeys } = composeFlags(null, false, KEYS);
    expect(flag("cycle")).toBe(true);
    expect(flag("anything-at-all")).toBe(true);
    expect(hiddenKeys).toEqual([]);
  });

  it("treats an absent flag as on for historical archive display", () => {
    const { flag, hiddenKeys } = composeFlags(context(), false, KEYS);
    expect(flag("labs")).toBe(true);
    expect(hiddenKeys).toEqual([]);
  });

  it("hides a feature the operator flag turned off", () => {
    const { flag, hiddenKeys } = composeFlags(context({ flags: { cycle: false } }), false, KEYS);
    expect(flag("cycle")).toBe(false);
    expect(flag("labs")).toBe(true);
    expect(hiddenKeys).toEqual(["cycle"]);
  });

  it("hides a feature the user hid from their own menu", () => {
    const { flag, hiddenKeys } = composeFlags(
      context({ hidden_features: ["travel"] }),
      false,
      KEYS,
    );
    expect(flag("travel")).toBe(false);
    expect(hiddenKeys).toEqual(["travel"]);
  });

  it("counts both kinds of hiding once each", () => {
    const { hiddenKeys } = composeFlags(
      context({ flags: { cycle: false, travel: true }, hidden_features: ["travel", "documents"] }),
      false,
      KEYS,
    );
    expect(hiddenKeys).toEqual(["cycle", "travel", "documents"]);
  });

  it("reveal turns everything back on without changing what counts as hidden", () => {
    const ctx = context({ flags: { cycle: false }, hidden_features: ["travel"] });
    const { flag, hiddenKeys } = composeFlags(ctx, true, KEYS);
    expect(flag("cycle")).toBe(true);
    expect(flag("travel")).toBe(true);
    // Still the honest answer to "what is being held back?" — the reveal control needs it.
    expect(hiddenKeys).toEqual(["cycle", "travel"]);
  });

  it("only reports keys this build knows about", () => {
    const { hiddenKeys } = composeFlags(
      context({ hidden_features: ["a-feature-from-a-newer-app"] }),
      false,
      KEYS,
    );
    expect(hiddenKeys).toEqual([]);
  });
});

describe("flagKeys", () => {
  it("covers the app's nav flags, hub children included", () => {
    const keys = flagKeys();
    expect(keys).toContain("labs"); // a plain nav item
    expect(keys).toContain("supplements"); // a Regimen hub child
    expect(keys).toContain("exercise_classes"); // an Exercise hub child
    expect(new Set(keys).size).toBe(keys.length);
  });

  it("covers the registry's own flags", () => {
    const keys = flagKeys([
      {
        id: "made-up",
        path: "/made-up",
        label: "Made up",
        flag: "a_section_only_flag",
        datasets: [],
        element: () => null as never,
      },
    ]);
    expect(keys).toContain("a_section_only_flag");
  });
});
