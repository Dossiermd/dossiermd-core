import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  defaultSchedule,
  describeSchedule,
  type DoseSchedule,
  type ScheduleTimingRefusal,
} from "@/lib/doseSchedule";
import { formatClock, setUserTimeZone, today } from "@/lib/utils";
import { DoseScheduleEditor } from "./DoseScheduleEditor";

// The canonical dose-schedule editor. Controlled: every interaction goes through the pure editor
// operations in lib/doseSchedule.ts, so these tests read the emitted value, not the DOM alone.

/** The controlled host the add/edit dialogs are, echoing the value it holds. */
function Harness() {
  const [v, setV] = useState(defaultSchedule("Europe/London"));
  return (
    <>
      <DoseScheduleEditor value={v} onChange={setV} idPrefix="t" kind="medication" />
      <output data-testid="json">{JSON.stringify(v)}</output>
    </>
  );
}

const DAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];

const value = (): DoseSchedule => JSON.parse(screen.getByTestId("json").textContent ?? "{}");
const times = () => value().slots.map((s) => s.time);
const summary = (container: HTMLElement) =>
  container.querySelector('[aria-live="polite"]') as HTMLElement;
const pressed = (el: HTMLElement) => el.getAttribute("aria-pressed");

afterEach(cleanup);

describe("DoseScheduleEditor", () => {
  it("picking specific days yields exactly the pressed weekdays", async () => {
    const user = userEvent.setup();
    render(<Harness />);
    await user.click(screen.getByRole("button", { name: "Specific days" }));

    // setPattern seeds today's weekday; toggle it off so the pressed set is ours alone.
    const days = screen.getByRole("group", { name: "Days of the week" });
    const todayName = DAY_NAMES[(new Date(`${today()}T12:00:00Z`).getUTCDay() + 6) % 7];
    for (const name of DAY_NAMES) {
      expect(pressed(within(days).getByRole("button", { name }))).toBe(
        name === todayName ? "true" : "false",
      );
    }
    await user.click(within(days).getByRole("button", { name: todayName }));
    expect(value().weekdays).toEqual([]);

    for (const name of ["Friday", "Monday", "Wednesday"]) {
      await user.click(within(days).getByRole("button", { name }));
    }
    expect(value().pattern).toBe("weekdays");
    expect(value().weekdays).toEqual([0, 2, 4]);
    const on = DAY_NAMES.filter(
      (name) => pressed(within(days).getByRole("button", { name })) === "true",
    );
    expect(on).toEqual(["Monday", "Wednesday", "Friday"]);
  });

  it("re-clicking the current pattern does not re-seed it", async () => {
    const user = userEvent.setup();
    render(<Harness />);
    await user.click(screen.getByRole("button", { name: "Specific days" }));
    const days = screen.getByRole("group", { name: "Days of the week" });
    const seeded = value().weekdays;
    // Add every other day, then click "Specific days" again: nothing may reset.
    for (const [i, name] of DAY_NAMES.entries()) {
      if (!seeded.includes(i)) await user.click(within(days).getByRole("button", { name }));
    }
    expect(value().weekdays).toEqual([0, 1, 2, 3, 4, 5, 6]);
    await user.click(screen.getByRole("button", { name: "Specific days" }));
    expect(value().weekdays).toEqual([0, 1, 2, 3, 4, 5, 6]);
  });

  it("applies the quick picks", async () => {
    const user = userEvent.setup();
    render(<Harness />);
    await user.click(screen.getByRole("button", { name: "Twice a day" }));
    expect(times()).toEqual(["08:00", "20:00"]);
    expect(pressed(screen.getByRole("button", { name: "Twice a day" }))).toBe("true");
    expect(pressed(screen.getByRole("button", { name: "Once a day" }))).toBe("false");

    await user.click(screen.getByRole("button", { name: "With meals" }));
    expect(value().slots).toEqual([
      { time: "08:00", label: "with_breakfast" },
      { time: "12:30", label: "with_lunch" },
      { time: "18:30", label: "with_dinner" },
    ]);
    expect((screen.getByLabelText("When 1") as HTMLSelectElement).value).toBe("with_breakfast");
    expect((screen.getByLabelText("When 3") as HTMLSelectElement).value).toBe("with_dinner");
    expect((screen.getByLabelText("Time 2") as HTMLInputElement).value).toBe("12:30");
  });

  it("adds times up to twelve, then disables Add a time", async () => {
    const user = userEvent.setup();
    render(<Harness />);
    const add = screen.getByRole("button", { name: "Add a time" }) as HTMLButtonElement;
    for (let i = 0; i < 11; i++) await user.click(add);
    expect(value().slots).toHaveLength(12);
    expect(screen.getAllByLabelText(/^Time \d+$/)).toHaveLength(12);
    expect(add.disabled).toBe(true);
    expect(screen.getByText("Up to 12 times a day")).toBeTruthy();
  });

  it("removes a time but never the last one", async () => {
    const user = userEvent.setup();
    render(<Harness />);
    await user.click(screen.getByRole("button", { name: "Twice a day" }));
    await user.click(screen.getByRole("button", { name: "Remove the 08:00 dose" }));
    expect(times()).toEqual(["20:00"]);
    expect(screen.queryByLabelText("Time 2")).toBeNull();
    const last = screen.getByRole("button", { name: "Remove the 20:00 dose" }) as HTMLButtonElement;
    expect(last.disabled).toBe(true);
  });

  it("choosing a label on an untimed slot moves it to the label's default time", async () => {
    const user = userEvent.setup();
    render(<Harness />);
    fireEvent.change(screen.getByLabelText("Time 1"), { target: { value: "" } });
    expect(value().slots).toEqual([{ time: null, label: null }]);

    await user.selectOptions(screen.getByLabelText("When 1"), "with_dinner");
    expect(value().slots).toEqual([{ time: "18:30", label: "with_dinner" }]);
    expect((screen.getByLabelText("Time 1") as HTMLInputElement).value).toBe("18:30");
  });

  it("the label menu offers No label plus Routine and Meals groups", () => {
    render(<Harness />);
    const select = screen.getByLabelText("When 1") as HTMLSelectElement;
    expect(select.options[0].textContent).toBe("No label");
    expect([...select.querySelectorAll("optgroup")].map((g) => g.label)).toEqual([
      "Routine",
      "Meals",
    ]);
    expect(select.options).toHaveLength(17);
  });

  it("Every few hours… replaces the times with evenly spaced ones", async () => {
    const user = userEvent.setup();
    render(<Harness />);
    const toggle = screen.getByRole("button", { name: "Every few hours…" });
    expect(toggle.getAttribute("aria-expanded")).toBe("false");
    await user.click(toggle);
    expect(toggle.getAttribute("aria-expanded")).toBe("true");

    const hours = screen.getByLabelText("Hours between doses");
    await user.clear(hours);
    await user.type(hours, "8");
    fireEvent.change(screen.getByLabelText("From"), { target: { value: "06:00" } });
    fireEvent.change(screen.getByLabelText("To"), { target: { value: "22:00" } });
    await user.click(screen.getByRole("button", { name: "Apply" }));

    expect(times()).toEqual(["06:00", "14:00", "22:00"]);
    expect(value().slots.every((s) => s.label === null)).toBe(true);
  });

  it("turning reminders on gives an untimed slot a time, with no alert", async () => {
    const user = userEvent.setup();
    render(<Harness />);
    fireEvent.change(screen.getByLabelText("Time 1"), { target: { value: "" } });
    await user.click(screen.getByRole("switch", { name: "Remind me" }));
    expect(value().remind).toBe(true);
    expect(times()).toEqual(["08:00"]);
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("clearing a time while reminders are on shows the alert instead of the summary", async () => {
    const user = userEvent.setup();
    const { container } = render(<Harness />);
    await user.click(screen.getByRole("switch", { name: "Remind me" }));
    fireEvent.change(screen.getByLabelText("Time 1"), { target: { value: "" } });

    expect(screen.getByRole("alert").textContent).toBe("Add a time to every dose to get reminders.");
    // DescribeSchedule is not meaningful on an invalid state — show only the alert.
    expect(summary(container).textContent).toBe("");

    fireEvent.change(screen.getByLabelText("Time 1"), { target: { value: "09:15" } });
    expect(screen.queryByRole("alert")).toBeNull();
    expect(summary(container).textContent).toBe(describeSchedule(value(), formatClock));
  });

  it("the summary is describeSchedule of the value, in the account's clock format", async () => {
    const user = userEvent.setup();
    const { container } = render(<Harness />);
    expect(summary(container).textContent).toBe(describeSchedule(value(), formatClock));
    await user.click(screen.getByRole("button", { name: "With meals" }));
    await user.click(screen.getByRole("button", { name: "Every few days" }));
    expect(summary(container).textContent).toBe(describeSchedule(value(), formatClock));
    expect(summary(container).textContent).toMatch(/^Every other day · 3 times a day · with breakfast/);
  });

  // The line under "Remind me" names the zone the times are in — the schedule's
  // own, which an edit keeps — not the editor's.
  it("names the schedule's time zone, and says when it is the viewer's own", () => {
    const at = (tz: string | null) => (
      <DoseScheduleEditor
        value={{ ...defaultSchedule(tz), remind: true }}
        onChange={() => {}}
        idPrefix="t"
        kind="medication"
      />
    );
    try {
      setUserTimeZone("Europe/London");
      const view = render(at("Australia/Sydney"));
      expect(screen.getByText("Times are in Australia/Sydney")).toBeTruthy();
      view.rerender(at("Europe/London"));
      expect(screen.getByText("Uses your time zone: Europe/London")).toBeTruthy();
      // A zoneless (legacy) schedule is saved in the viewer's zone, so it says that.
      view.rerender(at(null));
      expect(screen.getByText("Uses your time zone: Europe/London")).toBeTruthy();
    } finally {
      setUserTimeZone(null);
    }
  });

  it("offers the viewer's time zone only when the schedule has another one", async () => {
    const onChange = vi.fn();
    const sydney = { ...defaultSchedule("Australia/Sydney"), remind: true };
    const at = (value: DoseSchedule) => (
      <DoseScheduleEditor value={value} onChange={onChange} idPrefix="t" kind="medication" />
    );
    try {
      setUserTimeZone("Europe/London");
      const view = render(at(sydney));
      await userEvent.setup().click(screen.getByRole("button", { name: "Use London time" }));
      expect(onChange).toHaveBeenCalledExactlyOnceWith({ ...sydney, tz: "Europe/London" });
      for (const tz of ["Europe/London", null]) {
        view.rerender(at({ ...sydney, tz }));
        expect(screen.queryByRole("button", { name: "Use London time" })).toBeNull();
      }
    } finally {
      setUserTimeZone(null);
    }
  });

  it("As needed hides the Times section and the reminder switch", async () => {
    const user = userEvent.setup();
    const { container } = render(<Harness />);
    await user.click(screen.getByRole("button", { name: "As needed" }));

    expect(screen.getByText("No schedule — log a dose whenever you take one.")).toBeTruthy();
    expect(screen.queryByRole("group", { name: "Quick picks" })).toBeNull();
    expect(screen.queryByLabelText("Time 1")).toBeNull();
    expect(screen.queryByRole("button", { name: "Add a time" })).toBeNull();
    expect(screen.queryByRole("switch", { name: "Remind me" })).toBeNull();
    expect(summary(container).textContent).toBe("As needed");
  });

  it("each pattern shows its own inputs, bound to the schedule", async () => {
    const user = userEvent.setup();
    render(<Harness />);

    await user.click(screen.getByRole("button", { name: "Every few days" }));
    expect((screen.getByLabelText("Every") as HTMLInputElement).value).toBe("2");
    expect((screen.getByLabelText("Starting") as HTMLInputElement).value).toBe(today());
    fireEvent.change(screen.getByLabelText("Starting"), { target: { value: "2026-09-07" } });
    expect(value().anchor_date).toBe("2026-09-07");

    await user.click(screen.getByRole("button", { name: "Monthly" }));
    expect(screen.getByLabelText("On day")).toBeTruthy();
    // "Starting" only matters when the months skip.
    expect(screen.queryByLabelText("Starting")).toBeNull();
    const every = screen.getByLabelText("Every");
    await user.clear(every);
    expect(screen.getByRole("alert").textContent).toBe("Repeat every 1 to 12 months.");
    await user.type(every, "3");
    expect(value().every).toBe(3);
    expect(screen.getByLabelText("Starting")).toBeTruthy();

    await user.click(screen.getByRole("button", { name: "On/off cycle" }));
    expect((screen.getByLabelText("Days on") as HTMLInputElement).value).toBe("21");
    expect((screen.getByLabelText("Days off") as HTMLInputElement).value).toBe("7");
    expect(screen.getByLabelText("Cycle starts")).toBeTruthy();
  });

  it("every chip exposes aria-pressed; weekday chips are named by full day name", async () => {
    const user = userEvent.setup();
    render(<Harness />);
    await user.click(screen.getByRole("button", { name: "Specific days" }));
    for (const group of ["How often", "Days of the week", "Quick picks"]) {
      const chips = within(screen.getByRole("group", { name: group })).getAllByRole("button");
      expect(chips.length).toBeGreaterThan(0);
      for (const chip of chips) expect(["true", "false"]).toContain(pressed(chip));
    }
    const days = within(screen.getByRole("group", { name: "Days of the week" }));
    expect(days.getAllByRole("button")).toHaveLength(7);
    for (const name of DAY_NAMES) expect(days.getByRole("button", { name })).toBeTruthy();
  });
});


it("keeps all twelve slot fields and full label options reachable", () => {
  const value: DoseSchedule = {...defaultSchedule("Europe/London"), slots: Array.from({length: 12}, (_, i) => ({time: `${String(i + 8).padStart(2, "0")}:00`, label: null}))};
  render(<DoseScheduleEditor value={value} onChange={() => {}} idPrefix="twelve" kind="medication" />);
  expect(screen.getAllByLabelText(/^Time \d+$/)).toHaveLength(12);
  expect(screen.getAllByLabelText(/^When \d+$/)).toHaveLength(12);
  expect(screen.getByLabelText("Remove the 19:00 dose")).toBeTruthy();
  expect(screen.getByLabelText("When 12").textContent).toContain("Before breakfast");
});

// Timing reconciliation (vectors T1–T9 in doseSchedule.test.ts).
describe("timing reconciliation", () => {
  const S = (slots: DoseSchedule["slots"]): DoseSchedule => ({ ...defaultSchedule("Europe/London"), slots });
  function Host({ start, original = null, refusal = null }: {
    start: DoseSchedule; original?: DoseSchedule | null; refusal?: ScheduleTimingRefusal | null;
  }) {
    const [v, setV] = useState(start);
    const [r, setR] = useState(refusal);
    return (
      <>
        <DoseScheduleEditor value={v} onChange={setV} idPrefix="t" kind="medication"
          originalSchedule={original} refusal={r} onRefusalResolved={() => setR(null)} />
        <output data-testid="json">{JSON.stringify(v)}</output>
      </>
    );
  }
  const refusal: ScheduleTimingRefusal = {
    code: "schedule_label_time_conflict", message: "Check timing: ‘At night’ is saved with 08:00.",
    slot_index: 0, label: "night", time: "08:00", default_time: "21:00",
  };

  it("choosing a label sets its time and announces it politely", async () => {
    const user = userEvent.setup();
    render(<Host start={S([{ time: "08:00", label: null }])} />);
    await user.selectOptions(screen.getByLabelText("When 1"), "night");
    expect(value().slots).toEqual([{ time: "21:00", label: "night" }]);
    expect(screen.getByText("Time set to 21:00 for ‘At night’.").getAttribute("role")).toBe("status");
  });

  it("a typed time asks Use time only / Keep label time, and never repairs on its own", async () => {
    const user = userEvent.setup();
    render(<Host start={S([{ time: "21:00", label: "night" }])} />);
    fireEvent.change(screen.getByLabelText("Time 1"), { target: { value: "08:00" } });
    expect(value().slots).toEqual([{ time: "08:00", label: "night" }]);
    const group = screen.getByRole("group", { name: "Check timing: ‘At night’ is saved with 08:00." });
    expect(screen.getByLabelText("Time 1").getAttribute("aria-invalid")).toBe("true");
    await user.click(within(group).getByRole("button", { name: "Keep label time" }));
    expect(value().slots).toEqual([{ time: "21:00", label: "night" }]);
    fireEvent.change(screen.getByLabelText("Time 1"), { target: { value: "08:00" } });
    await user.click(screen.getByRole("button", { name: "Use time only" }));
    expect(value().slots).toEqual([{ time: "08:00", label: null }]);
    expect(screen.queryByRole("group", { name: /Check timing/ })).toBeNull();
  });

  it("a stored conflict is reviewed with Use 21:00 / Keep 08:00 without a label; opening writes nothing", async () => {
    const user = userEvent.setup();
    const stored = S([{ time: "08:00", label: "night" }]);
    const view = render(<Host start={stored} original={stored} />);
    expect(value()).toEqual(stored);
    expect(screen.getByText("Check timing: ‘At night’ is saved with 08:00.")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Use time only" })).toBeNull();
    await user.click(screen.getByRole("button", { name: "Use 21:00" }));
    expect(value().slots).toEqual([{ time: "21:00", label: "night" }]);
    view.unmount();
    render(<Host start={stored} original={stored} />);
    await user.click(screen.getByRole("button", { name: "Keep 08:00 without a label" }));
    expect(value().slots).toEqual([{ time: "08:00", label: null }]);
  });

  it("a duplicate time keeps the duplicate alert ahead of any timing question", async () => {
    const user = userEvent.setup();
    render(<Host start={S([{ time: "08:00", label: null }, { time: "21:00", label: null }])} />);
    await user.selectOptions(screen.getByLabelText("When 1"), "night");
    expect(value().slots).toEqual([{ time: "21:00", label: "night" }, { time: "21:00", label: null }]);
    expect(screen.getByRole("alert").textContent).toBe("Each time can only be used once.");
  });

  it("a server refusal focuses its slot, offers both choices, and leaves the other slot alone", async () => {
    const user = userEvent.setup();
    render(<Host start={S([{ time: "08:00", label: null }, { time: "12:00", label: null }])} refusal={refusal} />);
    expect(document.activeElement).toBe(screen.getByLabelText("Time 1"));
    expect(screen.getByLabelText("Time 1").getAttribute("aria-describedby")).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "Use 21:00" }));
    expect(value().slots).toEqual([{ time: "21:00", label: "night" }, { time: "12:00", label: null }]);
    expect(screen.queryByRole("button", { name: "Use 21:00" })).toBeNull();
  });

  it("a refusal naming a slot this draft doesn't have targets nothing", () => {
    render(<Host start={S([{ time: "09:00", label: null }])} refusal={refusal} />);
    expect(screen.queryByRole("button", { name: "Use 21:00" })).toBeNull();
    expect(document.activeElement).not.toBe(screen.getByLabelText("Time 1"));
  });

  it("names each remove button by its dose", () => {
    render(<Host start={S([{ time: "08:00", label: null }, { time: null, label: null }])} />);
    expect(screen.getByRole("button", { name: "Remove the 08:00 dose" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Remove dose 2" })).toBeTruthy();
  });
});
