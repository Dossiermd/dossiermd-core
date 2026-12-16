import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import type { ScreeningStatus } from "@/lib/screening";
import { ScreeningStatusRow } from "./ScreeningStatusRow";
afterEach(cleanup);
it("preserves the neutral nothing-recorded state", () => {
  render(<ScreeningStatusRow p={{ state: "no_record", def: { label: "Dental check", description: "Regular review" } } as ScreeningStatus} />);
  expect(screen.getByText("Nothing recorded")).toBeTruthy();
  expect(screen.queryByText("Due")).toBeNull();
});
