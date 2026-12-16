import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { useState } from "react";
import userEvent from "@testing-library/user-event";
import { MonthGrid } from "./MonthGrid";

afterEach(cleanup);

/**
 * At 390 px the header's controls (a caller's Reminders
 * button + Today + prev/next) couldn't shrink or wrap, so the Next arrow pushed the page wider
 * than the screen on Calendar, Dashboard and Cycle. jsdom has no layout, so this pins the class
 * contract; the real acceptance is a browser check at 320/390 px.
 */
function renderGrid() {
  render(
    <MonthGrid
      month={{ y: 2026, m: 8 }}
      onMonthChange={vi.fn()}
      headerActions={<button type="button">Reminders</button>}
    />,
  );
}

describe("MonthGrid header on narrow screens", () => {
  it("lets the header and its controls wrap onto a right-aligned second row", () => {
    renderGrid();
    const actions = screen.getByRole("button", { name: "Next month" }).parentElement!;
    expect(actions.classList.contains("flex-wrap")).toBe(true);
    expect(actions.classList.contains("ml-auto")).toBe(true);
    expect(actions.classList.contains("justify-end")).toBe(true);
    const header = actions.parentElement!;
    expect(header.classList.contains("flex-wrap")).toBe(true);
  });

  it("keeps the month label on one line", () => {
    renderGrid();
    const month = screen.getByRole("button", { name: /jump to a month/ });
    expect(month.classList.contains("whitespace-nowrap")).toBe(true);
  });

  it("guard: still renders every control inside the actions group (passes before the fix)", () => {
    renderGrid();
    const actions = screen.getByRole("button", { name: "Next month" }).parentElement!;
    for (const name of ["Previous month", "Next month", "Today", "Reminders"])
      expect(actions.contains(screen.getByRole("button", { name }))).toBe(true);
  });
});

import { act } from "@testing-library/react";
import { setUserFormatPreferences, clearUserFormatPreferences } from "@/lib/utils";
it("updates mounted calendar accessible dates from account policy", () => {
  setUserFormatPreferences({ country: "GB", timezone: "UTC" });
  try {
    render(<MonthGrid month={{ y: 2026, m: 5 }} onMonthChange={() => {}} onDayClick={() => {}} />);
    expect(screen.getByRole("button", { name: "22 June 2026" })).toBeTruthy();
    act(() => setUserFormatPreferences({ country: "US", timezone: "UTC" }));
    expect(screen.getByRole("button", { name: "June 22, 2026" })).toBeTruthy();
  } finally { act(clearUserFormatPreferences); }
});

describe("one date target per month cell", () => {
  afterEach(() => { vi.useRealTimers(); clearUserFormatPreferences(); });
  function mounted() {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date("2026-09-09T12:00:00Z"));
    setUserFormatPreferences({ country: "GB", timezone: "UTC" });
    const select = vi.fn();
    function Grid() {
      const [month, setMonth] = useState({ y: 2026, m: 8 });
      return <><button>Before</button><MonthGrid month={month} onMonthChange={setMonth} onDayClick={select} /><button>After</button></>;
    }
    render(<Grid />);
    return select;
  }
  it("has six rows, seven columns and one tab stop initially on today", () => {
    const select = mounted();
    const grid = screen.getByRole("grid");
    expect(within(grid).getAllByRole("row")).toHaveLength(6);
    const cells = within(grid).getAllByRole("gridcell");
    expect(cells).toHaveLength(42);
    expect(cells[9].getAttribute("aria-rowindex")).toBe("2");
    expect(cells[9].getAttribute("aria-colindex")).toBe("3");
    const buttons = within(grid).getAllByRole("button");
    expect(buttons.filter(b => b.tabIndex === 0)).toEqual([screen.getByRole("button", { name: "9 September 2026" })]);
    expect(select).not.toHaveBeenCalled();
  });
  it("moves focus, crosses months with Page keys, activates only on Enter/Space and lets Tab escape", async () => {
    const select = mounted();
    const user = userEvent.setup();
    const date = screen.getByRole("button", { name: "9 September 2026" });
    date.focus();
    await user.keyboard("{ArrowRight}{ArrowDown}{Home}");
    expect(document.activeElement).toBe(screen.getByRole("button", { name: "14 September 2026" }));
    await user.keyboard("{PageDown}");
    expect(document.activeElement).toBe(screen.getByRole("button", { name: "14 October 2026" }));
    await user.keyboard("{PageUp}{End}{Enter} ");
    expect(select.mock.calls.map(c => c[0])).toEqual(["2026-09-20", "2026-09-20"]);
    await user.tab();
    expect(document.activeElement).toBe(screen.getByRole("button", { name: "After" }));
    await user.tab({ shift: true });
    expect(document.activeElement).toBe(screen.getByRole("button", { name: "20 September 2026" }));
  });
  it("clamps the active date and announces a changed month without stealing header focus", () => {
    mounted();
    const next = screen.getByRole("button", { name: "Next month" });
    next.focus();
    fireEvent.click(next);
    const active = within(screen.getByRole("grid")).getAllByRole("button").filter(b => b.tabIndex === 0);
    expect(active[0].getAttribute("data-date")).toBe("2026-09-28");
    expect(document.activeElement).toBe(next);
    expect(screen.getByRole("status").textContent).toContain("28 September 2026");
  });
});
