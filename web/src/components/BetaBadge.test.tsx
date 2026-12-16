import { cleanup, render, screen } from "@testing-library/react";
import axe from "axe-core";
import { afterEach, expect, it } from "vitest";
import { BetaBadge } from "./BetaBadge";

afterEach(cleanup);

it("announces Beta once and provides no action", async () => {
  const { container } = render(<BetaBadge />);
  expect(screen.getAllByRole("note", { name: "Beta" })).toHaveLength(1);
  expect(screen.getByRole("note", { name: "Beta" }).textContent).toBe("Beta");
  expect(container.querySelector("button, a, [tabindex]")).toBeNull();
  const result = await axe.run(container, {
    rules: { "color-contrast": { enabled: false }, region: { enabled: false } },
  });
  expect(result.violations).toHaveLength(0);
});

// jsdom resolves no CSS variables, so axe's colour-contrast rule cannot measure this; pin the
// class instead. The shared `warning` variant is tone-on-tint (`text-ochre` on `bg-ochre-tint`,
// 4.34:1 in light mode — below AA — and `.high-contrast` redefines neither token). Foreground on
// the tint measures 13.4:1 light / 13.0:1 dark, matching Android StatusTag and iOS BetaBadge.
it("draws foreground text on the ochre tint, never tone-on-tint", () => {
  render(<BetaBadge />);
  const badge = screen.getByRole("note", { name: "Beta" });
  expect(badge.classList.contains("bg-ochre-tint")).toBe(true);
  expect(badge.classList.contains("text-foreground")).toBe(true);
  expect(badge.classList.contains("text-ochre")).toBe(false);
});
