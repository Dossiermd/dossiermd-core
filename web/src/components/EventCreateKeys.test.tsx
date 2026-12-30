import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { useState, type ReactElement } from "react";
import { beforeEach, describe, expect, it, vi, type Mock } from "vitest";
import { ApiError, NetworkError } from "@/lib/api";
import type { ScreeningDef } from "@/lib/screening";
import type { Member, QuestionnaireDef } from "@/lib/types";
import { AssessmentReminderDialog } from "./AssessmentReminderDialog";
import { ScheduleScreeningDialog } from "./ScreeningRow";
import { TakeAssessmentDialog } from "./TakeAssessmentDialog";
import { TriggersPanel } from "./TriggersPanel";

// Idempotency keys for the component createEvent callers. Every one of them creates a RECURRING
// reminder, so a retry after a lost response (a NetworkError: timeout, dropped connection, proxy
// 502 after the server committed) without a key leaves two reminders nagging forever. The retry
// must carry the SAME Idempotency-Key (the server replays the first create), and a new reminder
// after a success must carry a NEW one (the server replays on the header alone, so a stale key
// would answer the next create with the first one's receipt and store nothing). Twin: Android
// keyed the same callers in Z2.

const api = vi.hoisted(() => ({
  createEvent: vi.fn(),
  createAssessment: vi.fn(),
  listEvents: vi.fn(),
  updateEvent: vi.fn(),
  deleteEvent: vi.fn(),
  createEpisode: vi.fn(),
  getQuestionnaireCatalog: vi.fn(),
  getConditionPackCatalog: vi.fn(),
  getTriggerAnalysis: vi.fn(),
}));

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
// The hub's `?do=checkin` deep link needs a router + unit role; it is not what this is about.
vi.mock("@/lib/intent", () => ({ useDoIntent: () => {} }));
vi.mock("@/lib/roles", () => ({ useUnitRole: () => ({ canEdit: true }) }));
vi.mock("@/providers/AuthProvider", () => ({ useAuth: () => ({ user: { id: "user-1" } }) }));
// The real ApiError/NetworkError, with the harness's echoing api replaced by these mocks.
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  api,
}));

const MOOD = {
  key: "mood",
  name: "Mood check",
  short_name: "Mood",
  category: "mental_health",
  description: "One question.",
  instructions: "Answer the question.",
  sex: null,
  min_age: null,
  max_age: null,
  higher_is_worse: true,
  disclaimer: "Not a diagnosis.",
  citation: "",
  max_score: 1,
  questions: [
    {
      id: "q1",
      text: "Feeling low?",
      input: "options",
      count_min: 0,
      count_max: 0,
      options: [
        { label: "No", value: 0 },
        { label: "Yes", value: 1 },
      ],
    },
  ],
  item_flags: [],
  bands: [{ min: 0, max: 1, label: "Any", severity: "none", advice: null }],
} as unknown as QuestionnaireDef;

const alice = { id: "person-a", display_name: "Alice", is_self: true } as Member;

function renderWith(ui: ReactElement) {
  const queryClient = new QueryClient({
    defaultOptions: { mutations: { retry: false }, queries: { retry: false } },
  });
  return render(<QueryClientProvider client={queryClient}>{ui}</QueryClientProvider>);
}

/** The Idempotency-Key each createEvent call carried (its third, CreateOptions, argument). */
const keysOf = (fn: Mock) =>
  fn.mock.calls.map((c) => (c[2] as { idempotencyKey?: string } | undefined)?.idempotencyKey);

const calledTimes = (fn: Mock, n: number) => waitFor(() => expect(fn).toHaveBeenCalledTimes(n));

/** A lost first attempt, then the same reminder asked for again: both carry one well-formed key. */
async function expectRetryReusesTheKey(firstFailure: Error, submit: () => void | Promise<void>) {
  api.createEvent.mockRejectedValueOnce(firstFailure);
  await submit();
  await calledTimes(api.createEvent, 1);
  if (firstFailure instanceof ApiError && firstFailure.status === 422) await submit();
  else fireEvent.click(await screen.findByRole("button", { name: "Retry" }));
  await calledTimes(api.createEvent, 2);
  const [first, retry] = keysOf(api.createEvent);
  expect(typeof first).toBe("string");
  expect(first).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
  expect(retry).toBe(first);
}

/** Two creates whose keys must differ — the second is a new reminder, never a replay. */
function expectDifferentKeys() {
  const keys = keysOf(api.createEvent);
  expect(keys).toHaveLength(2);
  expect(keys[0]).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
  expect(keys[1]).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
  expect(keys[1]).not.toBe(keys[0]);
}

beforeEach(() => {
  for (const fn of Object.values(api)) fn.mockReset();
  api.createEvent.mockResolvedValue({ id: "e1" });
  api.createAssessment.mockResolvedValue({ id: "a1" });
  api.listEvents.mockResolvedValue([]);
  api.getQuestionnaireCatalog.mockResolvedValue({ questionnaires: [MOOD], crisis_resources: null });
  api.getConditionPackCatalog.mockResolvedValue({ packs: [] });
  api.getTriggerAnalysis.mockResolvedValue({ status: "locked", attacks_logged: 0, attacks_needed: 5, findings: [] });
  sessionStorage.clear();
});

describe("TriggersPanel (hub daily check-in reminder)", () => {
  const ui = <TriggersPanel familyId="f1" member={alice} packKey="migraine" recordId="r1" />;
  const toggleOn = async () => {
    const sw = await screen.findByRole("switch", { name: /remind me to check in daily/i });
    await waitFor(() => expect(sw.hasAttribute("disabled")).toBe(false));
    fireEvent.click(sw);
  };

  it("does not offer to set a reminder until it knows whether one is set", async () => {
    let refuse!: (error: Error) => void;
    api.listEvents.mockReturnValueOnce(new Promise((_, fail) => { refuse = fail; }));
    renderWith(ui);
    const sw = await screen.findByRole("switch", { name: /remind me to check in daily/i });
    expect(sw).toHaveProperty("disabled", true);
    refuse(new NetworkError());
    expect(await screen.findByText("Couldn't check whether a reminder is set.")).toBeTruthy();
    expect(sw).toHaveProperty("disabled", true);

    api.listEvents.mockResolvedValue([{ id: "e1", event_type: "checkin" }]);
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(sw.getAttribute("aria-checked")).toBe("true"));
    expect(sw).toHaveProperty("disabled", false);
    expect(screen.queryByText("Couldn't check whether a reminder is set.")).toBeNull();
    expect(api.createEvent).not.toHaveBeenCalled();
  });

  it("turns an off reminder on again instead of adding a second", async () => {
    api.listEvents.mockResolvedValue([{ id: "e1", event_type: "checkin", remind: false }]);
    api.updateEvent.mockResolvedValue({});
    renderWith(ui);
    await toggleOn();
    await waitFor(() => expect(api.updateEvent).toHaveBeenCalledWith("f1", "e1", { remind: true }));
    expect(api.createEvent).not.toHaveBeenCalled();
    expect(api.listEvents).toHaveBeenCalledWith("f1", { member_id: "person-a", include_off: true });
  });

  it("shows the check-in reminder that is on, not an older one that is off", async () => {
    api.listEvents.mockResolvedValue([{ id: "e1", event_type: "checkin", remind: false }, { id: "e2", event_type: "checkin", remind: true }]);
    renderWith(ui);
    const sw = await screen.findByRole("switch", { name: /remind me to check in daily/i });
    await waitFor(() => expect(sw.getAttribute("aria-checked")).toBe("true"));
  });

  it("triggersPanelRetryReusesTheKey", async () => {
    renderWith(ui);
    await expectRetryReusesTheKey(new NetworkError(), toggleOn);
  });

  it("starts a reviewed new check-in reminder without automatically sending", async () => {
    renderWith(ui);
    api.createEvent.mockRejectedValueOnce(new ApiError(409, "spent", undefined, true));
    await toggleOn(); await screen.findByRole("alert");
    fireEvent.click(screen.getByRole("button", { name: "Start a new entry" }));
    fireEvent.click(screen.getByRole("button", { name: "Start new entry" }));
    expect(api.createEvent).toHaveBeenCalledTimes(1);
    await toggleOn(); await calledTimes(api.createEvent, 2);
    expectDifferentKeys();
  });

  it("triggersPanelNewReminderAfterSuccessGetsANewKey", async () => {
    renderWith(ui);
    await toggleOn();
    await calledTimes(api.createEvent, 1);
    // The events read still says "no reminder" (it was deleted elsewhere): a new one is a new create.
    await toggleOn();
    await calledTimes(api.createEvent, 2);
    expectDifferentKeys();
  });
});

describe("AssessmentReminderDialog", () => {
  const ui = (
    <AssessmentReminderDialog
      familyId="f1"
      memberId="person-a"
      memberName="Alice"
      trigger={<button type="button">Reminders</button>}
    />
  );
  const openAndPick = async () => {
    if (!screen.queryByRole("dialog")) fireEvent.click(screen.getByRole("button", { name: "Reminders" }));
    const dialog = await screen.findByRole("dialog");
    // Still on the cadence step after a failed attempt; otherwise pick once the catalog is in.
    if (!within(dialog).queryByRole("button", { name: /every month/i })) {
      fireEvent.click(await within(dialog).findByRole("button", { name: /mood check/i }));
    }
  };
  const scheduleMonthly = async () => {
    await openAndPick();
    const btn = await within(screen.getByRole("dialog")).findByRole("button", { name: /every month/i });
    await waitFor(() => expect(btn.hasAttribute("disabled")).toBe(false));
    fireEvent.click(btn);
  };

  it("assessmentReminderRetryReusesTheKey", async () => {
    renderWith(ui);
    await expectRetryReusesTheKey(new NetworkError(), scheduleMonthly);
  });

  it("starts a reviewed new assessment reminder without automatically sending", async () => {
    renderWith(ui);
    api.createEvent.mockRejectedValueOnce(new ApiError(409, "spent", undefined, true));
    await scheduleMonthly(); await screen.findByRole("alert");
    fireEvent.click(screen.getByRole("button", { name: "Start a new entry" }));
    fireEvent.click(screen.getByRole("button", { name: "Start new entry" }));
    expect(api.createEvent).toHaveBeenCalledTimes(1);
    await scheduleMonthly(); await calledTimes(api.createEvent, 2);
    expectDifferentKeys();
  });

  it("assessmentReminderNewReminderAfterSuccessGetsANewKey", async () => {
    renderWith(ui);
    await scheduleMonthly();
    await calledTimes(api.createEvent, 1);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    await scheduleMonthly();
    await calledTimes(api.createEvent, 2);
    expectDifferentKeys();
  });

  it("assessmentReminderCannotChangeQuestionnaireWhileUnconfirmed", async () => {
    renderWith(ui);
    api.createEvent.mockRejectedValueOnce(new NetworkError());
    await scheduleMonthly();
    await screen.findByRole("alert");
    expect(within(screen.getByRole("dialog")).getByRole("button", { name: /choose a different questionnaire/i }).hasAttribute("disabled")).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await calledTimes(api.createEvent, 2);
    expect(keysOf(api.createEvent)[1]).toBe(keysOf(api.createEvent)[0]);
  });
});

describe("TakeAssessmentDialog (post-save re-take reminder)", () => {
  // Controlled and held open, so the schedule step stays on screen after a success.
  const ui = (
    <TakeAssessmentDialog
      familyId="f1"
      memberId="person-a"
      memberName="Alice"
      defaultKey="mood"
      open
      onOpenChange={() => {}}
    />
  );
  const reachScheduleStep = async () => {
    fireEvent.click(await screen.findByRole("radio", { name: "Yes" }));
    fireEvent.submit(screen.getByRole("dialog").querySelector("form")!);
    await screen.findByText(/track mood over time/i);
  };
  const scheduleMonthly = async () => {
    const btn = await screen.findByRole("button", { name: /every month/i });
    await waitFor(() => expect(btn.hasAttribute("disabled")).toBe(false));
    fireEvent.click(btn);
  };

  it("takeAssessmentRetryReusesTheKey", async () => {
    renderWith(ui);
    await reachScheduleStep();
    await expectRetryReusesTheKey(new NetworkError(), scheduleMonthly);
  });

  it("takeAssessmentNewReminderAfterSuccessGetsANewKey", async () => {
    renderWith(ui);
    await reachScheduleStep();
    await scheduleMonthly();
    await calledTimes(api.createEvent, 1);
    await scheduleMonthly();
    await calledTimes(api.createEvent, 2);
    expectDifferentKeys();
  });
});

describe("ScheduleScreeningDialog", () => {
  const def = { key: "colon", label: "Colon cancer screening", intervalYears: 10 } as unknown as ScreeningDef;
  // onClose is a no-op, so the same instance is asked for a second reminder after a success.
  const ui = <ScheduleScreeningDialog familyId="f1" memberId="person-a" def={def} onClose={() => {}} />;
  const submit = async () => {
    fireEvent.change(screen.getByLabelText("Date"), { target: { value: "2030-01-15" } });
    const btn = screen.getByRole("button", { name: /^schedule$/i });
    await waitFor(() => expect(btn.hasAttribute("disabled")).toBe(false));
    fireEvent.submit(screen.getByRole("dialog").querySelector("form")!);
  };

  it("screening hides and reopens the same unknown draft after confirmation", async () => {
    api.createEvent.mockRejectedValueOnce(new NetworkError()).mockResolvedValue({ id: "event-1" });
    function Host() {
      const [open, setOpen] = useState(true);
      return <><button onClick={() => setOpen(true)}>Open screening</button><ScheduleScreeningDialog
        familyId="f1" memberId="person-a" def={def} open={open} onClose={() => setOpen(false)} /></>;
    }
    renderWith(<Host />);
    await submit(); await screen.findByRole("alert");
    fireEvent.click(screen.getByRole("button", { name: "Close" }));
    fireEvent.click(await screen.findByRole("button", { name: "Leave form" }));
    fireEvent.click(screen.getByRole("button", { name: "Open screening" }));
    expect((screen.getByLabelText("Date") as HTMLInputElement).value).toBe("2030-01-15");
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await calledTimes(api.createEvent, 2);
    expect(api.createEvent.mock.calls[1]).toEqual(api.createEvent.mock.calls[0]);
  });

  it("starts a reviewed new screening without automatically sending", async () => {
    renderWith(ui);
    api.createEvent.mockRejectedValueOnce(new ApiError(409, "spent", undefined, true));
    await submit(); await screen.findByRole("alert");
    fireEvent.click(screen.getByRole("button", { name: "Start a new entry" }));
    fireEvent.click(screen.getByRole("button", { name: "Start new entry" }));
    expect(api.createEvent).toHaveBeenCalledTimes(1);
    await submit(); await calledTimes(api.createEvent, 2);
    expectDifferentKeys();
  });

  it("screeningRetryReusesTheKey", async () => {
    renderWith(ui);
    await expectRetryReusesTheKey(new NetworkError(), submit);
  });

  it("screeningNewReminderAfterSuccessGetsANewKey", async () => {
    renderWith(ui);
    await submit();
    await calledTimes(api.createEvent, 1);
    await submit();
    await calledTimes(api.createEvent, 2);
    expectDifferentKeys();
  });

  it("screeningA422KeepsTheKey", async () => {
    // A validation answer wrote nothing, and an earlier lost attempt may still have committed:
    // the fixed retry must stay under the same key (dropsCreateKey keeps it on a 422).
    renderWith(ui);
    await expectRetryReusesTheKey(new ApiError(422, "scheduled_for: invalid", undefined, true), submit);
  });

  it("screeningA409ParksTheAttemptForHistoryReview", async () => {
    renderWith(ui);
    api.createEvent.mockRejectedValueOnce(new ApiError(409, "idempotency key already used", undefined, true));
    await submit();
    await screen.findByRole("alert");
    expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
    expect(api.createEvent).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("button", { name: /^schedule$/i }).hasAttribute("disabled")).toBe(true);
  });
});


it("associates simultaneous screening errors with distinct form IDs", async () => {
  api.createEvent.mockRejectedValue(new ApiError(409, "spent", undefined, true));
  const def = { key: "colon", label: "Colon cancer screening", intervalYears: 10 } as unknown as ScreeningDef;
  renderWith(<>{["person-a", "person-b"].map((memberId) => <ScheduleScreeningDialog key={memberId}
    familyId="f1" memberId={memberId} def={def} onClose={() => {}} />)}</>);
  const forms = [...document.querySelectorAll("form")];
  for (const form of forms) {
    fireEvent.change(form.querySelector('input[type="date"]')!, { target: { value: "2030-01-15" } });
    fireEvent.submit(form);
  }
  await waitFor(() => expect(document.querySelectorAll('[role="alert"]')).toHaveLength(2));
  const ids = [...document.querySelectorAll('[role="alert"]')].map((alert) => alert.id);
  expect(new Set(ids).size).toBe(2);
  for (const form of forms) expect(form.getAttribute("aria-describedby")).toBe(form.querySelector('[role="alert"]')?.id);
});
