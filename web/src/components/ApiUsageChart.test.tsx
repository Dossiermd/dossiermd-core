import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import { clearUserFormatPreferences, formatDate, setUserFormatPreferences } from "@/lib/utils";
import { ApiUsageChart } from "./ApiUsageChart";

afterEach(() => { cleanup(); clearUserFormatPreferences(); });

it.each([{ points: [] }, { points: [{ day: "2026-10-25", requests: 0, errors: 0 }] }])("keeps zero usage truthful", ({ points }) => {
  render(<ApiUsageChart points={points} />);
  expect(screen.getByText("No requests yet")).toBeTruthy();
  expect(screen.getByRole("table", { name: "Daily API usage" })).toBeTruthy();
  expect(screen.queryByText(/n =/)).toBeNull();
});

it.each(["Europe/London", "Asia/Kathmandu"])("renders calendar days and integer counts in %s", (zone) => {
  setUserFormatPreferences({ timezone: zone, date_style: zone === "Europe/London" ? "dmy" : "ymd" });
  const points = [1, 2, 10_001].map((requests, i) => ({ day: `2026-10-${24 + i}`, requests, errors: i }));
  const { container } = render(<ApiUsageChart points={points} />);
  expect(screen.getByText("10004 requests in the last 30 days · 3 errors")).toBeTruthy();
  expect(screen.getByRole("img", { name: "Requests per day" })).toBeTruthy();
  const ticks = [...container.querySelectorAll("[data-y-tick]")].map((el) => Number(el.getAttribute("data-y-tick")));
  expect(ticks).toContain(0);
  expect(ticks.every(Number.isInteger)).toBe(true);
  expect(container.querySelectorAll("rect[data-requests]")).toHaveLength(3);
  const table = within(screen.getByRole("table", { name: "Daily API usage" }));
  for (const label of ["Date", "Requests", "Errors"]) expect(table.getByRole("columnheader", { name: label })).toBeTruthy();
  points.forEach((point) => {
    const row = table.getByText(formatDate(point.day)).closest("tr")!;
    expect([...row.querySelectorAll("td")].map((td) => td.textContent)).toEqual([formatDate(point.day), String(point.requests), String(point.errors)]);
  });
  expect(screen.queryByText(/n =/)).toBeNull();
});

it("gives one request a visible bar and singular accessible total", () => {
  const { container } = render(<ApiUsageChart points={[{ day: "2026-10-25", requests: 1, errors: 0 }]} />);
  expect(screen.getByText("1 request in the last 30 days")).toBeTruthy();
  expect(Number(container.querySelector("rect[data-requests]")?.getAttribute("width"))).toBeGreaterThan(0);
});
