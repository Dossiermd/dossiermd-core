import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { toast } from "sonner";
import { describeSchedule, type DoseSchedule } from "@/lib/doseSchedule";
import type { Member, Supplement } from "@/lib/types";
import { formatClock, setUserTimeZone, today } from "@/lib/utils";
import { clearPrivateOmitted, notePrivateOmitted, PRIVATE_OMITTED_MESSAGE } from "@/lib/privateOmitted";
import { QuickDoseDialog } from "./QuickDoseDialog";

const state = vi.hoisted(() => ({
  listSupplements: vi.fn(),
  logSupplement: vi.fn(),
  navigate: vi.fn(),
  // Feature keys that are off for this user (operator flag off, or hidden by the user).
  off: new Set<string>(),
}));

vi.mock("@/lib/api", () => ({
  sessionEpoch: () => 0, LOCAL_PHI_CLEARED_EVENT: "dm-local-phi-cleared", ApiError: class ApiError extends Error {},
  api: { listSupplements: state.listSupplements, logSupplement: state.logSupplement },
}));
vi.mock("@/providers/AuthProvider", () => ({ useAuth: () => ({ user: { id: "u1" } }) }));
vi.mock("react-router-dom", async (orig) => ({
  ...(await orig<typeof import("react-router-dom")>()),
  useNavigate: () => state.navigate,
}));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/lib/featureFlags", () => ({
  useFeatureFlags: () => (key: string) => !state.off.has(key),
}));

// Quick add's "Log a dose" was a
// free-text logger that never touched the tracked regimen. It now lists what the person
// actually tracks and logs against it.

const mia = { id: "m1", display_name: "Mia" } as Member;
const sam = { id: "m2", display_name: "Sam" } as Member;

const daily = (...times: string[]): DoseSchedule => ({
  pattern: "daily",
  every: 1,
  weekdays: [],
  month_day: null,
  cycle_on: null,
  cycle_off: null,
  anchor_date: "2026-09-07",
  slots: times.map((time) => ({ time, label: null })),
  remind: false,
  tz: "Europe/London",
});
const MON_WED_FRI: DoseSchedule = { ...daily("09:00"), pattern: "weekdays", weekdays: [0, 2, 4] };
const AS_NEEDED: DoseSchedule = { ...daily(), pattern: "as_needed" };

function supp(over: Partial<Supplement>): Supplement {
  return {
    id: "s",
    member_id: "m1",
    active: true,
    frequency: "daily",
    schedule: daily("08:00"),
    due_today: true,
    is_course: false,
    course_complete: false,
    days_remaining: null,
    started_on: "2026-09-07",
    ended_on: null,
    name: "Item",
    brand: null,
    dose: null,
    dose_unit: null,
    form: null,
    timing: null,
    intake_timing: null,
    kind: "supplement",
    route: null,
    prescriber: null,
    source_url: null,
    notes: null,
    storage: null,
    nutrients: {},
    supplement_class: null,
    code_system: null,
    unii_code: null,
    unii_display: null,
    exclude_from_processing: false,
    taken_today: false,
    doses_today: 0,
    target_per_day: 1,
    adherence_30d: null,
    reminder_event_id: null,
    reminder_times: [],
    ...over,
  };
}

const METFORMIN = supp({
  id: "med_met",
  kind: "medication",
  name: "Metformin",
  dose: 500,
  dose_unit: "mg",
  schedule: daily("08:00", "20:00"),
  doses_today: 1,
  target_per_day: 2,
});
const LISINOPRIL = supp({
  id: "med_lis",
  kind: "medication",
  name: "Lisinopril",
  dose: 10,
  dose_unit: "mg",
  schedule: MON_WED_FRI,
  due_today: false,
});
const VITAMIN_D = supp({ id: "sup_d", name: "Vitamin D3", dose: 1000, dose_unit: "IU" });
const MAGNESIUM = supp({
  id: "sup_mg",
  name: "Magnesium",
  schedule: AS_NEEDED,
  frequency: "as_needed",
  due_today: false,
  target_per_day: null,
});
const FINISHED_COURSE = supp({
  id: "med_amox",
  kind: "medication",
  name: "Amoxicillin",
  is_course: true,
  course_complete: true,
});
const STOPPED = supp({ id: "med_ator", kind: "medication", name: "Atorvastatin", active: false });

const MIAS = [VITAMIN_D, METFORMIN, FINISHED_COURSE, MAGNESIUM, STOPPED, LISINOPRIL];
const SAMS = [supp({ id: "sam_iron", member_id: "m2", name: "Iron" })];

function open(onOpenChange = vi.fn()) {
  const qc = new QueryClient({
    defaultOptions: { mutations: { retry: false }, queries: { retry: false } },
  });
  render(
    <QueryClientProvider client={qc}>
      <QuickDoseDialog
        familyId="f1"
        members={[mia, sam]}
        defaultMemberId="m1"
        open
        onOpenChange={onOpenChange}
      />
    </QueryClientProvider>,
  );
  return { onOpenChange, dialog: screen.getByRole("dialog") };
}

const items = () => screen.findByRole("radiogroup", { name: "Medications and supplements" });
const logButton = () => screen.getByRole("button", { name: "Log dose" }) as HTMLButtonElement;
const precedes = (a: Node, b: Node) =>
  !!(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING);

beforeEach(() => {
  state.listSupplements.mockImplementation(async (_f: string, p: { member_id: string }) =>
    p.member_id === "m2" ? SAMS : MIAS,
  );
  state.logSupplement.mockResolvedValue({ id: "intake" });
});

afterEach(() => {
  vi.useRealTimers();
  setUserTimeZone(null);
  cleanup();
  state.listSupplements.mockReset();
  state.logSupplement.mockReset();
  state.navigate.mockReset();
  state.off.clear();
  vi.mocked(toast.success).mockReset();
  vi.mocked(toast.error).mockReset();
});

describe("QuickDoseDialog", () => {
  // Twins: native QuickDoseRows suites; stored large doses must remain viewable and loggable.
  it("renders and logs a stored 1e20 dose without changing the regimen amount", async () => {
    state.listSupplements.mockResolvedValue([supp({ ...METFORMIN, dose: 1e20 })]);
    open();
    const group = await items();
    const row = within(group).getByRole("radio", { name: /Metformin/ });
    expect(row.textContent).toContain("100000000000000000000 mg");
    fireEvent.click(row);
    expect(screen.getByLabelText("Dose")).toHaveProperty("value", "100000000000000000000 mg");
    fireEvent.click(logButton());
    await waitFor(() => expect(state.logSupplement).toHaveBeenCalledOnce());
    expect(state.logSupplement.mock.calls[0][2]).not.toHaveProperty("dose");
  });

  it("never says nothing is tracked when private medications were left out", async () => {
    state.listSupplements.mockResolvedValue([]);
    notePrivateOmitted("/families/f1/supplements?member_id=m1", true);
    try {
      open();
      await waitFor(() => expect(state.listSupplements).toHaveBeenCalled());
      expect(await screen.findByText(PRIVATE_OMITTED_MESSAGE)).toBeTruthy();
      await waitFor(() => expect(screen.queryByText("Loading…")).toBeNull());
      expect(screen.queryByText("Nothing tracked for Mia yet")).toBeNull();
    } finally {
      clearPrivateOmitted();
    }
  });

  it("is titled and explains itself", () => {
    const { dialog } = open();
    expect(within(dialog).getByRole("heading", { name: "Log a dose" })).toBeTruthy();
    expect(within(dialog).getByText("Record a dose of something you already track.")).toBeTruthy();
    expect((within(dialog).getByLabelText("Person") as HTMLSelectElement).value).toBe("m1");
  });

  it("lists medications then supplements, each alphabetical", async () => {
    open();
    const group = await items();
    const radios = within(group).getAllByRole("radio");
    expect(radios.map((r) => r.textContent)).toEqual([
      expect.stringMatching(/^Lisinopril/),
      expect.stringMatching(/^Metformin/),
      expect.stringMatching(/^Magnesium/),
      expect.stringMatching(/^Vitamin D3/),
    ]);
    const meds = within(group).getByText("Medications");
    const supps = within(group).getByText("Supplements");
    expect(precedes(meds, radios[0])).toBe(true);
    expect(precedes(radios[1], supps)).toBe(true);
    expect(precedes(supps, radios[2])).toBe(true);
    expect(state.listSupplements).toHaveBeenCalledWith("f1", { member_id: "m1" });
  });

  // Twin order (Android `quickDoseRows` String.CASE_INSENSITIVE_ORDER, iOS lowercased compare):
  // case-insensitive CODE-POINT order, not locale collation — an accented initial sorts after
  // "z" on every platform, and names equal but for case keep the order they came in.
  it("sorts names like its Android and iOS twins", async () => {
    state.listSupplements.mockResolvedValue([
      supp({ id: "a", name: "Ölbaum" }),
      supp({ id: "b", name: "Zinc" }),
      supp({ id: "c", name: "Iron" }),
      supp({ id: "d", name: "iron" }),
      supp({ id: "e", name: "echinacea" }),
    ]);
    open();
    const group = await items();
    expect(within(group).getAllByRole("radio").map((r) => r.textContent)).toEqual([
      expect.stringMatching(/^echinacea/),
      expect.stringMatching(/^Iron/),
      expect.stringMatching(/^iron/),
      expect.stringMatching(/^Zinc/),
      expect.stringMatching(/^Ölbaum/),
    ]);
  });

  it("lists only active items", async () => {
    open();
    const group = await items();
    expect(within(group).queryByText("Amoxicillin")).toBeNull();
    expect(within(group).queryByText("Atorvastatin")).toBeNull();
  });

  it("shows each row's schedule and today's status", async () => {
    // Due or not is read from the schedule on its own day, not the row's
    // `due_today` — so pin a Saturday, when the Mon/Wed/Fri item is not due.
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date("2026-09-26T12:00:00Z"));
    open();
    const group = await items();
    const row = (name: string) => within(group).getByRole("radio", { name: new RegExp(name) });
    expect(row("Metformin").textContent).toContain(
      describeSchedule(METFORMIN.schedule!, formatClock),
    );
    expect(row("Metformin").textContent).toContain("1 of 2 today");
    expect(row("Lisinopril").textContent).toContain(
      describeSchedule(MON_WED_FRI, formatClock),
    );
    expect(row("Lisinopril").textContent).toContain("Not due today");
    expect(row("Vitamin D3").textContent).toContain("0 of 1 today");
    expect(row("Magnesium").textContent).toContain("As needed");
  });

  it("enables Log dose only once a row is picked, and prefills its dose", async () => {
    open();
    const group = await items();
    expect(logButton().disabled).toBe(true);
    const metformin = within(group).getByRole("radio", { name: /Metformin/ });
    fireEvent.click(metformin);
    expect(metformin.getAttribute("aria-checked")).toBe("true");
    expect((screen.getByLabelText("Dose") as HTMLInputElement).value).toBe("500 mg");
    expect(logButton().disabled).toBe(false);
  });

  it("is one tab stop, and arrow keys move the pick", async () => {
    open();
    const group = await items();
    const radios = within(group).getAllByRole("radio");
    expect(radios.map((r) => r.tabIndex)).toEqual([0, -1, -1, -1]);
    fireEvent.keyDown(radios[0], { key: "ArrowDown" });
    expect(radios[0].getAttribute("aria-checked")).toBe("true");
    fireEvent.keyDown(radios[0], { key: "ArrowDown" });
    expect(radios[1].getAttribute("aria-checked")).toBe("true");
    expect(document.activeElement).toBe(radios[1]);
    fireEvent.keyDown(radios[1], { key: "End" });
    expect(radios[3].getAttribute("aria-checked")).toBe("true");
    expect(radios.map((r) => r.tabIndex)).toEqual([-1, -1, -1, 0]);
  });

  it("logs the standard dose without a dose override", async () => {
    const { onOpenChange } = open();
    const group = await items();
    fireEvent.click(within(group).getByRole("radio", { name: /Metformin/ }));
    fireEvent.click(logButton());

    await waitFor(() => expect(state.logSupplement).toHaveBeenCalledTimes(1));
    const [fid, id, body] = state.logSupplement.mock.calls[0];
    expect(fid).toBe("f1");
    expect(id).toBe("med_met");
    expect(Object.keys(body).sort()).toEqual(["taken_at", "taken_on"]);
    expect(body.taken_on).toBe(today());
    // Left untouched, "when" is the moment Log dose was pressed.
    expect(Math.abs(Date.now() - new Date(body.taken_at).getTime())).toBeLessThan(5_000);
    await waitFor(() =>
      expect(toast.success).toHaveBeenCalledWith("Logged Metformin for Mia"),
    );
    expect(onOpenChange).toHaveBeenCalledWith(false);
  });

  // Quick add's dose: a Log retried after a lost response is the
  // same dose under the same Idempotency-Key; the server matches a key per family, not per item,
  // so another item is another dose and must not replay the first one's intake.
  it("a retry reuses the dose key; picking another item after confirmation takes a new one", async () => {
    state.logSupplement.mockReset();
    state.logSupplement
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValue({ id: "intake" });
    const { onOpenChange } = open();
    const group = await items();
    fireEvent.click(within(group).getByRole("radio", { name: /Metformin/ }));
    fireEvent.click(logButton());
    await waitFor(() => expect(state.logSupplement).toHaveBeenCalledTimes(1));
    // A lost answer freezes the original: Log dose and the item picker stay locked.
    const retry = await screen.findByRole("button", { name: "Retry" });
    expect(logButton().disabled).toBe(true);
    fireEvent.click(within(group).getByRole("radio", { name: /Vitamin D3/ }));
    expect(within(group).getByRole("radio", { name: /Metformin/ }).getAttribute("aria-checked")).toBe("true");
    fireEvent.click(retry);
    await waitFor(() => expect(state.logSupplement).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false));
    // Confirmation retires the attempt; the next pick is a new intent with a new key.
    await waitFor(() => expect(within(group).getByRole("radio", { name: /Metformin/ }).getAttribute("aria-checked")).toBe("false"));
    fireEvent.click(within(await items()).getByRole("radio", { name: /Vitamin D3/ }));
    fireEvent.click(logButton());
    await waitFor(() => expect(state.logSupplement).toHaveBeenCalledTimes(3));

    const keys = state.logSupplement.mock.calls.map((c) => c[3]?.idempotencyKey);
    expect(keys[0]).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
    expect(keys[1]).toBe(keys[0]);
    expect(state.logSupplement.mock.calls[1][1]).toBe(state.logSupplement.mock.calls[0][1]);
    expect(state.logSupplement.mock.calls[2][1]).toBe("sup_d");
    expect(keys[2]).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
    expect(keys[2]).not.toBe(keys[0]);
  });

  it("asks before closing over a dose whose answer never arrived, and closes at once without one", async () => {
    state.logSupplement.mockReset();
    state.logSupplement.mockRejectedValueOnce(new Error("offline")).mockResolvedValue({ id: "intake" });
    const { onOpenChange } = open();
    fireEvent.click(within(await items()).getByRole("radio", { name: /Metformin/ }));
    fireEvent.keyDown(screen.getByRole("dialog", { name: "Log a dose" }), { key: "Escape" });
    expect(onOpenChange).toHaveBeenCalledTimes(1); // Nothing was sent, so nothing to ask about.
    onOpenChange.mockClear();

    fireEvent.click(logButton());
    await screen.findByRole("button", { name: "Retry" });
    fireEvent.keyDown(screen.getByRole("dialog", { name: "Log a dose" }), { key: "Escape" });
    fireEvent.click(await screen.findByRole("button", { name: "Keep editing" }));
    await waitFor(() => expect(screen.queryByRole("button", { name: "Leave form" })).toBeNull());
    expect(onOpenChange).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "Close" }));
    fireEvent.click(await screen.findByRole("button", { name: "Leave form" }));
    expect(onOpenChange).toHaveBeenCalledExactlyOnceWith(false);
    expect(state.logSupplement).toHaveBeenCalledTimes(1);
    // The host still shows it here: the same attempt is there to retry, under its own key.
    fireEvent.click(await screen.findByRole("button", { name: "Retry" }));
    await waitFor(() => expect(state.logSupplement).toHaveBeenCalledTimes(2));
    expect(state.logSupplement.mock.calls[1][3]).toEqual(state.logSupplement.mock.calls[0][3]);
  });

  it("sends the edited dose when it differs from the standard one", async () => {
    open();
    const group = await items();
    fireEvent.click(within(group).getByRole("radio", { name: /Metformin/ }));
    fireEvent.change(screen.getByLabelText("Dose"), { target: { value: "1000 mg" } });
    fireEvent.click(logButton());
    await waitFor(() => expect(state.logSupplement).toHaveBeenCalledTimes(1));
    expect(state.logSupplement.mock.calls[0][2]).toMatchObject({ dose: "1000 mg" });
  });

  it("logs a backdated dose on the chosen date", async () => {
    open();
    const group = await items();
    fireEvent.click(within(group).getByRole("radio", { name: /Vitamin D3/ }));
    fireEvent.change(screen.getByLabelText("When (date)"), { target: { value: "2026-09-01" } });
    fireEvent.change(screen.getByLabelText("When (time)"), { target: { value: "07:45" } });
    fireEvent.click(logButton());
    await waitFor(() => expect(state.logSupplement).toHaveBeenCalledTimes(1));
    const body = state.logSupplement.mock.calls[0][2];
    expect(body.taken_on).toBe("2026-09-01");
    expect(body.taken_at).toBe(new Date("2026-09-01T07:45:00").toISOString());
  });

  it("files a dose on its schedule's own day, not the account's", async () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    setUserTimeZone("Europe/London");
    // 22:30 in London on the 9th is already the 10th in Auckland.
    vi.setSystemTime(new Date("2026-09-09T21:30:00Z"));
    state.listSupplements.mockResolvedValue([supp({ name: "Metformin", kind: "medication", schedule: { ...daily("08:00"), tz: "Pacific/Auckland" } })]);
    open();
    fireEvent.click(await screen.findByRole("radio", { name: /Metformin/ }));
    fireEvent.click(logButton());
    await waitFor(() => expect(state.logSupplement).toHaveBeenCalledTimes(1));
    expect(state.logSupplement.mock.calls[0][2]).toEqual({ taken_on: "2026-09-10", taken_at: "2026-09-09T21:30:00.000Z" });
  });

  // The same words on all three clients. Pinned on Android (`a dose later than now
  // is refused`) and iOS (`testADoseLaterThanNowIsRefused`); a web-only regression would
  // otherwise pass CI.
  it("refuses a dose later than now", async () => {
    // The date can't pass today (the input's `max`), so the future is later today: 09:00 now,
    // 21:00 typed.
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date(2026, 8, 26, 9, 0));
    open();
    const group = await items();
    fireEvent.click(within(group).getByRole("radio", { name: /Vitamin D3/ }));
    fireEvent.change(screen.getByLabelText("When (time)"), { target: { value: "21:00" } });
    fireEvent.click(logButton());
    expect(toast.error).toHaveBeenCalledWith("A dose can't be logged in the future.");
    expect(state.logSupplement).not.toHaveBeenCalled();
    // Now or earlier logs.
    fireEvent.change(screen.getByLabelText("When (time)"), { target: { value: "08:30" } });
    fireEvent.click(logButton());
    await waitFor(() => expect(state.logSupplement).toHaveBeenCalledTimes(1));
  });

  // Regression: clearing Date or Time (the picker's Clear button, or
  // Backspace on a segment) left "Log dose" enabled, and pressing it threw
  // "RangeError: Invalid time value" out of the submit handler — nothing logged, no message.
  it.each(["When (date)", "When (time)"])("won't log with %s cleared", async (label) => {
    open();
    const group = await items();
    fireEvent.click(within(group).getByRole("radio", { name: /Metformin/ }));
    fireEvent.change(screen.getByLabelText(label), { target: { value: "" } });
    expect(logButton().disabled).toBe(true);
    // Enter in the Dose field submits the form even past a disabled button in jsdom.
    fireEvent.submit(logButton().closest("form")!);
    expect(state.logSupplement).not.toHaveBeenCalled();
    // Refilling it makes the dose loggable again.
    fireEvent.change(screen.getByLabelText(label), {
      target: { value: label === "When (date)" ? today() : "00:00" },
    });
    expect(logButton().disabled).toBe(false);
  });

  it("names both When inputs with their visible label", async () => {
    open();
    const group = await items();
    fireEvent.click(within(group).getByRole("radio", { name: /Metformin/ }));
    expect(screen.getByLabelText("When (date)")).toBeTruthy();
    expect(screen.getByLabelText("When (time)")).toBeTruthy();
  });

  it("shows the empty state with add links when nothing is tracked", async () => {
    state.listSupplements.mockResolvedValue([FINISHED_COURSE, STOPPED]);
    const { onOpenChange } = open();
    expect(
      await screen.findByRole("heading", { name: "Nothing tracked for Mia yet" }),
    ).toBeTruthy();
    expect(screen.queryByRole("radiogroup")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Add a new medication" }));
    expect(state.navigate).toHaveBeenCalledWith("/medications/m1?do=add-supplement");
    expect(onOpenChange).toHaveBeenCalledWith(false);
  });

  it("links to adding a new supplement for the chosen person", async () => {
    const { onOpenChange } = open();
    await items();
    fireEvent.click(screen.getByRole("button", { name: "Add a new supplement" }));
    expect(state.navigate).toHaveBeenCalledWith("/supplements/m1?do=add-supplement");
    expect(onOpenChange).toHaveBeenCalledWith(false);
  });

  // Ruling (Android/iOS QuickDoseSheet hide them the same way): a link to a
  // page that is off for this user would land on a redirect home or a "feature off" panel.
  it("hides the add links for pages that are off for this user", async () => {
    state.off.add("medications");
    open();
    await items();
    expect(screen.queryByRole("button", { name: "Add a new medication" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Add a new supplement" }));
    expect(state.navigate).toHaveBeenCalledWith("/supplements/m1?do=add-supplement");
    cleanup();

    state.off.clear();
    state.off.add("supplements");
    open();
    await items();
    expect(screen.queryByRole("button", { name: "Add a new supplement" })).toBeNull();
    expect(screen.getByRole("button", { name: "Add a new medication" })).toBeTruthy();
    cleanup();

    state.off.add("medications");
    open();
    // Nothing to add from here: no links, and no stray separator left behind.
    expect(await screen.findByRole("heading", { name: "Log a dose" })).toBeTruthy();
    await items();
    expect(screen.queryByRole("button", { name: /Add a new/ })).toBeNull();
    expect(screen.queryByText("·")).toBeNull();
  });

  it("shows both add links when both pages are on", async () => {
    open();
    await items();
    expect(screen.getByRole("button", { name: "Add a new medication" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Add a new supplement" })).toBeTruthy();
    expect(screen.getByText("·")).toBeTruthy();
  });

  it("changing the person refetches that person's list", async () => {
    open();
    let group = await items();
    fireEvent.click(within(group).getByRole("radio", { name: /Metformin/ }));
    fireEvent.change(screen.getByLabelText("Person"), { target: { value: "m2" } });

    await waitFor(() =>
      expect(state.listSupplements).toHaveBeenCalledWith("f1", { member_id: "m2" }),
    );
    group = await items();
    await within(group).findByRole("radio", { name: /Iron/ });
    expect(within(group).queryByText("Metformin")).toBeNull();
    // The pick belonged to the other person — nothing is selected for Sam yet.
    expect(logButton().disabled).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "Add a new medication" }));
    expect(state.navigate).toHaveBeenCalledWith("/medications/m2?do=add-supplement");
  });
});

it.each(["medication", "supplement"] as const)("badges the private %s in explicit quick-dose inspection", async kind => {
  state.listSupplements.mockResolvedValue([supp({ kind, name: "Zinnia private name", dose: 7.5, dose_unit: "mg", exclude_from_processing: true })]);
  open();
  await items();
  expect(screen.getByText("Kept private")).toBeTruthy();
  expect(screen.getByRole("radio", { name: /Zinnia private name/ }).textContent).toContain("7.5 mg");
  expect(state.logSupplement).not.toHaveBeenCalled();
});
