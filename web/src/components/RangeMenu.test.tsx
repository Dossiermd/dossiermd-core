import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { useState } from "react";
import { afterEach, expect, it } from "vitest";
import type { TimeRangeSel } from "@/lib/timeRange";
import { RangeMenu } from "./RangeMenu";

afterEach(cleanup);

function Host() {
  const [value, setValue] = useState<TimeRangeSel>({ preset: "90d" });
  return <RangeMenu value={value} onChange={setValue} />;
}

it("offers a custom range and goes back to the window it came from", () => {
  render(<Host />);
  fireEvent.change(screen.getByLabelText("Time range"), { target: { value: "custom" } });
  expect(screen.getByLabelText("From date")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Exit custom range" }));
  expect((screen.getByLabelText("Time range") as HTMLSelectElement).value).toBe("90d");
});

it("names each window in words", () => {
  render(<Host />);
  expect(screen.getAllByRole("option").map((o) => o.textContent)).toEqual([
    "7 days", "14 days", "30 days", "90 days", "1 year", "All time", "Custom…",
  ]);
});
