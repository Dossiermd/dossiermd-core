import { describe, expect, it } from "vitest";
import {
  associationPhrase,
  isNotable,
  TIER_LABEL,
  tierBadgeClass,
  type TriggerFinding,
} from "@/lib/triggers";

const finding = (over: Partial<TriggerFinding>): TriggerFinding =>
  ({
    feature: "alcohol",
    label: "Alcohol",
    direction: "present",
    tier: "strong",
    odds_ratio: 3,
    ci_low: 1.5,
    ci_high: 6,
    p_value: 0.01,
    n_case_exposed: 10,
    n_attacks_with_data: 12,
    ...over,
  }) as TriggerFinding;

describe("triggers presentation helpers", () => {
  it("labels every tier", () => {
    expect(TIER_LABEL.strong).toBeTruthy();
    expect(TIER_LABEL.insufficient).toBe("Not enough data");
  });

  it("badges strong/possible distinctly from muted tiers", () => {
    expect(tierBadgeClass("strong")).not.toBe(tierBadgeClass("none"));
    expect(tierBadgeClass("insufficient")).toContain("muted");
  });

  it("phrases associations as 'more/less likely', never causal", () => {
    const up = associationPhrase(finding({ odds_ratio: 3, label: "Alcohol" }));
    expect(up).toMatch(/3.0× more likely/);
    expect(up).not.toMatch(/cause/i);
    const down = associationPhrase(finding({ odds_ratio: 0.5 }));
    expect(down).toMatch(/2.0× less likely/);
    expect(associationPhrase(finding({ odds_ratio: null }))).toMatch(/Not enough data/);
  });

  it("treats only strong/possible as notable", () => {
    expect(isNotable("strong")).toBe(true);
    expect(isNotable("possible")).toBe(true);
    expect(isNotable("none")).toBe(false);
    expect(isNotable("insufficient")).toBe(false);
  });
});
