import { readFileSync } from "node:fs";
import { join } from "node:path";
import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import { HubShareBlock } from "@/components/hubs/HubShareBlock";
import type { HubShare } from "@/lib/hubTypes";

// Generated immediately before this run by test_glucose_egress_renderer_responses.
// No checked-in/mock payload fallback: missing response artifacts fail this gate.
const responses = process.env.DM_HUB_RENDER_RESPONSES;
if (!responses) throw new Error("Generate real ASGI responses with DM_HUB_RENDER_RESPONSES first.");
afterEach(cleanup);

for (const surface of ["share", "print"] as const) {
  for (const scenario of ["out", "in", "mixed", "empty", "sparse"]) {
    it(`${surface}: renders the server target share for ${scenario} readings`, () => {
      const hub = (JSON.parse(readFileSync(join(responses, `${scenario}.json`), "utf8")) as Record<string, HubShare>)[surface];
      const summary = hub.data!.tiles[0].glucose_summary;
      render(<HubShareBlock hub={hub} />);
      if (scenario === "empty" || scenario === "sparse") {
        expect(screen.queryByText(/% in target/)).toBeNull();
        expect(screen.queryByText("In target")).toBeNull();
        return;
      }
      const target = summary!.percentages!.within.toFixed(0);
      expect(screen.getByText((_, node) => node?.tagName === "P" && node.textContent === `${target}% in target`)).toBeTruthy();
      const row = screen.getByText("In target").closest("li")!;
      expect(within(row).getByText(`${target}%`)).toBeTruthy();
    });
  }
}
