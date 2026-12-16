import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import type { TriggerAnalysis } from "@/lib/triggers";
import { TRIGGER_FALLBACK_DISCLAIMER, TriggerFindings } from "./TriggerFindings";

afterEach(cleanup);

describe("TriggerFindings (fed an analysis — the shared/printed/archived half)", () => {
  it("holds results until enough attacks are logged", () => {
    render(
      <TriggerFindings
        analysis={{ pack: "migraine", status: "locked", attacks_logged: 3, attacks_needed: 8, window_days: 180, findings: [] } as unknown as TriggerAnalysis}
        disclaimer={null}
      />,
    );
    expect(screen.getByText("Pattern-finding unlocks at 8 attacks")).toBeTruthy();
    expect(screen.getByRole("progressbar")).toBeTruthy();
  });

  it("says plainly when nothing stands out", () => {
    render(
      <TriggerFindings
        analysis={{ pack: "migraine", status: "ready", attacks_logged: 12, attacks_needed: 8, window_days: 180, findings: [] } as unknown as TriggerAnalysis}
        disclaimer={TRIGGER_FALLBACK_DISCLAIMER}
      />,
    );
    expect(screen.getByText(/No clear patterns yet across 180 days/)).toBeTruthy();
    expect(screen.getByText(TRIGGER_FALLBACK_DISCLAIMER)).toBeTruthy();
  });
});
