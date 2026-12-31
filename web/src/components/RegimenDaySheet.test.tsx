import { act, cleanup, fireEvent, render, screen, within, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import postcss from "postcss";
import tailwindcss from "tailwindcss";
import { demoSupplements } from "../../.storybook/withApp";
import { clearUserFormatPreferences, setUserFormatPreferences } from "@/lib/utils";
import { declarations } from "../test/themeContrast";
import { RegimenDaySheet } from "./RegimenDaySheet";

afterEach(() => { cleanup(); clearUserFormatPreferences(); vi.restoreAllMocks(); });
const supplement = {...demoSupplements[0], name: "Example medicine", started_on: "2026-09-01"};
const rows = [
  {id: "intake-0802", taken_on: "2026-09-06", taken_at: "2026-09-06T07:02:00Z", dose: "2.5 mg"},
  {id: "intake-date-only", taken_on: "2026-09-06", taken_at: null, dose: null},
];
const props = {open: true, onOpenChange: vi.fn(), date: "2026-09-06", personName: "Sam Rivera", supplement, canEdit: true};
it("shows account-zone times, actual overrides and dated accessible removal descriptions", () => {
  setUserFormatPreferences({ country: "GB", timezone: "Europe/London", time_style: "h24" });
  const remove = vi.fn();
  render(<RegimenDaySheet {...props} history={{state: "known", value: rows}} onRemove={remove} />);
  expect(screen.getByText("08:02")).toBeTruthy(); expect(screen.getByText("Time not recorded")).toBeTruthy();
  expect(screen.getByText("2.5 mg")).toBeTruthy();
  const button = within(screen.getByText("2.5 mg").closest("li")!).getByRole("button", {name: "Remove this entry"});
  const description = document.getElementById(button.getAttribute("aria-describedby")!)!;
  expect(description.textContent).toContain("Remove the 08:02 dose");
  expect(description.textContent).toContain("Sam Rivera"); expect(description.textContent).toContain("Example medicine");
  fireEvent.click(button);
  expect(screen.getByRole("dialog", {name: "Remove this entry?"}).textContent).toContain("Sam Rivera");
  expect(remove).not.toHaveBeenCalled();
});
it("updates the open sheet and confirmation when account date, clock and zone preferences change", () => {
  setUserFormatPreferences({ country: "GB", timezone: "Europe/London" });
  const remove = vi.fn();
  render(<RegimenDaySheet {...props} history={{state: "known", value: rows}} onRemove={remove} />);
  const sheet = screen.getByRole("dialog", {name: "Dose history"});
  fireEvent.click(screen.getAllByRole("button", {name: "Remove this entry"})[0]);
  expect(sheet.textContent).toContain("Sunday, 6 September 2026");
  expect(screen.getByRole("dialog", {name: "Remove this entry?"}).textContent).toContain("Remove the 08:02 dose");

  act(() => setUserFormatPreferences({ country: "US", timezone: "Asia/Kathmandu" }));
  expect(sheet.textContent).toContain("Sunday, September 6, 2026");
  expect(screen.getByRole("dialog", {name: "Remove this entry?"}).textContent).toContain("Remove the 12:47 PM dose");
  expect(screen.getByText("12:47 PM")).toBeTruthy();
  expect(screen.getByText("Time not recorded")).toBeTruthy();
  expect(remove).not.toHaveBeenCalled();
});
it("expects nothing on a paused day or a day under an older schedule", () => {
  const paused = {...supplement, schedule_from: "2026-09-04",
    spans: [{id: "a", started_on: "2026-09-01", ended_on: "2026-09-05"}, {id: "b", started_on: "2026-09-10", ended_on: null}]};
  const { rerender } = render(<RegimenDaySheet {...props} supplement={paused} date="2026-09-07" history={{state: "known", value: []}} />);
  expect(screen.getByText(/0 taken · not scheduled/)).toBeTruthy();
  rerender(<RegimenDaySheet {...props} supplement={paused} date="2026-09-03" history={{state: "known", value: []}} />);
  expect(screen.getByText(/0 taken · earlier schedule/)).toBeTruthy();
  rerender(<RegimenDaySheet {...props} supplement={paused} date="2026-09-04" history={{state: "known", value: []}} />);
  expect(screen.getByText(/0 taken · \d expected/)).toBeTruthy();
});
it.each(["pending", "unavailable"] as const)("does not fabricate zero taken from %s history", state => {
  render(<RegimenDaySheet {...props} history={{state}} />);
  expect(screen.queryByText(/0.*taken/)).toBeNull(); expect(screen.queryByRole("button", {name: "Remove this entry"})).toBeNull();
  if (state === "unavailable") expect(screen.getByText("Dose history is unavailable. Try again.")).toBeTruthy();
});
it.each(["2024-02-03", "2026-09-08"])("reports %s as not loaded when outside the fetched dates", date => {
  render(<RegimenDaySheet {...props} date={date} history={{state: "known", value: []}}
    coverage={{start: "2025-09-07", end: "2026-09-07"}} onRemove={vi.fn()} />);
  expect(screen.getByText("Dose history not loaded for this date.")).toBeTruthy();
  expect(screen.queryByText(/0 taken/)).toBeNull();
  expect(screen.queryByRole("button", {name: "Remove this entry"})).toBeNull();
});
it("disambiguates identical times with recorded amounts and entry positions", () => {
  render(<RegimenDaySheet {...props} history={{state: "known", value: [rows[0], {...rows[0], id: "second", dose: "5 mg"}]}} onRemove={vi.fn()} />);
  const descriptions = screen.getAllByRole("button", {name: "Remove this entry"}).map(b => document.getElementById(b.getAttribute("aria-describedby")!)!.textContent);
  expect(descriptions[0]).toContain("2.5 mg · entry 1 of 2"); expect(descriptions[1]).toContain("5 mg · entry 2 of 2");
});
it("suppresses a late removal callback after the sheet is dismissed", async () => {
  let finish!: () => void;
  const remove = vi.fn(() => new Promise<void>(resolve => { finish = resolve; }));
  const view = render(<RegimenDaySheet {...props} history={{state: "known", value: rows}} onRemove={remove} />);
  fireEvent.click(screen.getAllByRole("button", {name: "Remove this entry"})[0]);
  fireEvent.click(within(screen.getByRole("dialog", {name: "Remove this entry?"})).getByRole("button", {name: "Remove this entry"}));
  view.rerender(<RegimenDaySheet {...props} open={false} history={{state: "known", value: rows}} onRemove={remove} />);
  finish(); await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(remove).toHaveBeenCalledExactlyOnceWith("intake-0802");
});

it("announces read failure and exposes its retry without a count", () => {
  const retry = vi.fn();
  render(<RegimenDaySheet {...props} history={{state: "unavailable"}} onRetry={retry} />);
  fireEvent.click(screen.getByRole("button", {name: "Try again"}));
  expect(retry).toHaveBeenCalledOnce(); expect(screen.queryByText(/0 taken/)).toBeNull();
});
it("keeps confirmation actions large", () => {
  render(<RegimenDaySheet {...props} history={{state: "known", value: rows}} onRemove={vi.fn()} />);
  fireEvent.click(screen.getAllByRole("button", {name: "Remove this entry"})[0]);
  const confirmation = screen.getByRole("dialog", {name: "Remove this entry?"});
  expect(confirmation.className).toContain("[&_button]:min-h-11");
});

// A full Tailwind build over each config's real content globs (the viewer case checks its own globs
// still reach these classes). It took 9.6 s on CI by 2026-12-07 and grows with src/, so it gets its
// own budget rather than the suite's 10 s default.
it.each(["./tailwind.config.js", "../viewer/tailwind.config.js"])("honors reduced motion on both sheets and backdrops with %s", async config => {
  // jsdom does not evaluate media queries. Compile the actual utilities and resolve the
  // active cascade, including selector specificity; a class-name check missed this bug.
  const css = (await postcss([tailwindcss(config)]).process("@tailwind utilities;", {from: undefined})).root;
  const reduced = css.clone();
  reduced.walkAtRules("media", rule => {
    if (rule.params === "(prefers-reduced-motion: reduce)") rule.replaceWith(...(rule.nodes ?? []));
    else rule.remove();
  });
  function checkMotion(dialog: HTMLElement) {
    const backdrops = Array.from(document.querySelectorAll<HTMLElement>(".backdrop-blur-sm[data-state=open]"));
    expect(backdrops.length).toBeGreaterThan(0);
    for (const element of [dialog, ...backdrops]) {
      expect(declarations(element, css).animation).toMatch(/^(slide-up|fade-in) /);
      expect(declarations(element, reduced).animation).toBe("none");
    }
  }
  render(<RegimenDaySheet {...props} history={{state: "known", value: rows}} onRemove={vi.fn()} />);
  checkMotion(screen.getByRole("dialog", {name: "Dose history"}));
  fireEvent.click(screen.getAllByRole("button", {name: "Remove this entry"})[0]);
  checkMotion(screen.getByRole("dialog", {name: "Remove this entry?"}));
}, 60_000);

it("counts a skipped dose beside the taken ones", () => {
  setUserFormatPreferences({ country: "GB", timezone: "Europe/London", time_style: "h24" });
  render(<RegimenDaySheet {...props} history={{state: "known", value: [{...rows[0], dose: null, status: "skipped"}, rows[1]]}} />);
  expect(screen.getByText(/^1 taken · 1 skipped · /)).toBeTruthy();
  expect(screen.getByText("Skipped · 08:02")).toBeTruthy();
});
