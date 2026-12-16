import { act, cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import { clearUserFormatPreferences, setUserFormatPreferences } from "@/lib/utils";
import { Timeline } from "./Timeline";

afterEach(() => { cleanup(); clearUserFormatPreferences(); });

it("renders full instants in the account zone while civil days stay fixed, and updates in place", () => {
  setUserFormatPreferences({ country: "GB", timezone: "Asia/Kathmandu" });
  render(<Timeline items={[
    { id: "instant", date: "2026-06-22T23:30:00Z", kind: "Visit", title: "Overnight visit" },
    { id: "civil", date: "2026-06-22", kind: "Condition", title: "Civil day" },
  ]} />);
  expect(screen.getByText("23/06/2026")).toBeTruthy();
  expect(screen.getByText("22/06/2026")).toBeTruthy();
  act(() => setUserFormatPreferences({ country: "US", timezone: "Asia/Kathmandu" }));
  expect(screen.getByText("06/23/2026")).toBeTruthy();
  expect(screen.getByText("06/22/2026")).toBeTruthy();
});

it("moves instants between displayed years on mounted timezone changes while civil dates stay put", () => {
  const items = [
    { id: "instant", date: "2026-12-31T23:30:00Z", kind: "Visit", title: "Overnight visit" },
    { id: "civil", date: "2026-12-31", kind: "Condition", title: "Civil day" },
  ];
  setUserFormatPreferences({ country: "GB", timezone: "UTC" });
  render(<Timeline items={items} />);
  expect(within(screen.getByRole("region", { name: "2026" })).getByText("Overnight visit")).toBeTruthy();
  expect(screen.queryByRole("region", { name: "2027" })).toBeNull();
  act(() => setUserFormatPreferences({ country: "GB", timezone: "Asia/Kathmandu" }));
  const nextYear = screen.getByRole("region", { name: "2027" });
  expect(within(nextYear).getByText("Overnight visit")).toBeTruthy();
  expect(within(nextYear).getByText("01/01/2027")).toBeTruthy();
  expect(within(screen.getByRole("region", { name: "2026" })).getByText("Civil day")).toBeTruthy();
  act(() => setUserFormatPreferences({ country: "US", timezone: "America/Los_Angeles" }));
  expect(screen.queryByRole("region", { name: "2027" })).toBeNull();
  expect(within(screen.getByRole("region", { name: "2026" })).getByText("Overnight visit")).toBeTruthy();
  expect(screen.getAllByText("12/31/2026")).toHaveLength(2);
  expect(items[0].date).toBe("2026-12-31T23:30:00Z");
});
