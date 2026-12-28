import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { ReactElement, ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi, type Mock } from "vitest";
import { ApiError } from "@/lib/api";
import { ImmunizationsPage } from "./ImmunizationsPage";
import { TreatmentsPage } from "./TreatmentsPage";

// Idempotency keys on the immunisation and treatment-cycle creates. A dose recorded twice reads as
// an extra dose in the schedule; a treatment added twice arms a second set of infusion-day
// reminders and counts twice against the unit's cycle limit.
//
// And the key must not outlive what it was minted for: the server replays on the header alone,
// so a key still held once the user has moved on (another dose, another person) answers the NEXT
// create with the first one's receipt — "Dose recorded", and nothing stored. A definitive answer
// (404: a replay of a dose deleted since; 409: the key belongs to another request) drops the key
// for the same reason. Every other failure — a 422, a 429, a NetworkError — KEEPS it: the earlier
// unanswered attempt may have committed, and a fresh key on the retry would store it twice
// (`dropsCreateKey` in lib/idempotency.ts).

const api = vi.hoisted(() => ({
  createImmunization: vi.fn(),
  createTreatmentCycle: vi.fn(),
  createEvent: vi.fn(),
}));
const person = { id: "m1", display_name: "Robert", birth_date: "2019-01-01", is_self: true };
const sibling = { id: "m2", display_name: "Rosa", birth_date: "2021-06-01", is_self: false };
// The member the page's route points at; switched in place to re-use the page for another person.
const route = vi.hoisted(() => ({ activeMember: "m1" }));

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/providers/AuthProvider", () => ({ useAuth: () => ({ user: { id: "u1", onboarding: { immunizations: "done" } } }) }));
vi.mock("@/providers/UnitProvider", () => ({
  useUnit: () => ({ activeUnit: { id: "f1", role: "owner" } }),
}));
vi.mock("@/lib/memberRoute", () => ({
  useMemberRoute: () => ({ activeMember: route.activeMember }),
}));
vi.mock("@/components/WriteGate", () => ({
  WriteGate: ({ children }: { children: ReactNode }) => <>{children}</>,
}));
vi.mock("@/lib/api", () => ({
  sessionEpoch: () => 0,
  LOCAL_PHI_CLEARED_EVENT: "dossiermd:local-phi-cleared",
  ApiError: class ApiError extends Error {
    constructor(
      public status: number,
      message: string,
      public detail?: unknown,
      public isApiResponse = false,
    ) {
      super(message);
    }
  },
  api: {
    ...api,
    listMembers: vi.fn(async () => [person, sibling]),
    listImmunizations: vi.fn(async () => []),
    listTreatmentCycles: vi.fn(async () => []),
    unitUsage: vi.fn(async () => ({ default_private: false })),
  },
}));

function renderPage(ui: ReactElement) {
  const client = new QueryClient({
    defaultOptions: { mutations: { retry: false }, queries: { retry: false } },
  });
  const wrap = (el: ReactElement) => (
    <QueryClientProvider client={client}>
      <MemoryRouter>{el}</MemoryRouter>
    </QueryClientProvider>
  );
  const result = render(wrap(ui));
  // A NEW element each time: re-passing the same element object lets React bail out of the
  // re-render, and the page would never see the route switch.
  return { rerender: (next: ReactElement) => result.rerender(wrap(next)) };
}

const keysOf = (fn: Mock) =>
  fn.mock.calls.map((c) => (c[c.length - 1] as { idempotencyKey?: string } | undefined)?.idempotencyKey);
const calledTimes = (fn: Mock, n: number) => waitFor(() => expect(fn).toHaveBeenCalledTimes(n));
const dialog = () => screen.getByRole("dialog");

/** Two submits whose keys must differ — the second is a new create, never a replay. */
function expectDifferentKeys(fn: Mock) {
  const keys = keysOf(fn);
  expect(keys).toHaveLength(2);
  expect(keys[1]).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
  expect(keys[1]).not.toBe(keys[0]);
}

/** After an UNCONFIRMED save the form stays up with "Retry" (same key, same details). */
const retryWrite = async () => fireEvent.click(await screen.findByRole("button", { name: "Retry" }));

/** After a DEFINITIVE refusal the attempt "can't be retried": starting again asks to confirm
 *  (a duplicate may already be saved), then the next submit is a fresh create. */
const startNewEntry = async () => {
  fireEvent.click(await screen.findByRole("button", { name: "Start a new entry" }));
  fireEvent.click(await screen.findByRole("button", { name: "Start new entry" }));
  await waitFor(() => expect(screen.queryByRole("button", { name: "Start new entry" })).toBeNull());
};

/** A definitive answer (a 4xx) to the first submit: the next one is a fresh create. */
async function expectAnAnswerDropsTheKey(fn: Mock, submit: () => unknown) {
  fn.mockRejectedValueOnce(new ApiError(404, "not found", undefined, true));
  await submit();
  await calledTimes(fn, 1);
  await startNewEntry();
  await submit();
  await calledTimes(fn, 2);
  expectDifferentKeys(fn);
}

/** A non-definitive answer (a 422/429 — nothing replayed, maybe nothing reserved) after an
 *  unanswered attempt: the retry must keep the key, or a committed first attempt is stored twice. */
async function expectAnErrorKeepsTheKey(fn: Mock, status: number, submit: () => unknown) {
  fn.mockRejectedValueOnce(new Error("offline")).mockRejectedValueOnce(new ApiError(status, "no", undefined, true));
  await submit();
  await calledTimes(fn, 1);
  await retryWrite();
  await calledTimes(fn, 2);
  // The earlier attempt is still unconfirmed whatever this answer was (a 422 or 429 replayed
  // nothing), so the form keeps offering Retry under the same key.
  await retryWrite();
  await calledTimes(fn, 3);
  const keys = keysOf(fn);
  expect(keys[0]).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
  expect(keys[1]).toBe(keys[0]);
  expect(keys[2]).toBe(keys[0]);
}

beforeEach(() => {
  for (const fn of Object.values(api)) fn.mockReset();
  route.activeMember = "m1";
});

describe("ImmunizationsPage", () => {
  /** Tap ✓ on the first dose that needs attention, then confirm its date. The dialog closes on
   *  Confirm, so a retry after a lost response is a second tap on the same row. */
  const markFirstDose = async () => {
    // The dialog stays up after an unconfirmed or refused save: submit it again as it is.
    if (!screen.queryByRole("dialog")) {
      const [tick] = await screen.findAllByRole("button", { name: /^Record .* as given$/ });
      fireEvent.click(tick);
    }
    fireEvent.submit(dialog().querySelector("form")!);
  };
  const dialogClosed = () => waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

  it("aScheduleDoseRetryReusesTheKeyUntilItSaves", async () => {
    api.createImmunization.mockRejectedValueOnce(new Error("offline")).mockResolvedValue({ id: "i1" });
    renderPage(<ImmunizationsPage />);

    await markFirstDose();
    await calledTimes(api.createImmunization, 1);
    await retryWrite();
    await calledTimes(api.createImmunization, 2);
    await dialogClosed();
    // Saved — so a later record of that dose (say, after deleting it) is a new create.
    await markFirstDose();
    await calledTimes(api.createImmunization, 3);

    const [first, retry, afterSave] = keysOf(api.createImmunization);
    expect(first).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
    expect(retry).toBe(first);
    expect(afterSave).toBeTruthy();
    expect(afterSave).not.toBe(first);
  });

  it("aRecordDoseCardRetryReusesTheKey", async () => {
    api.createImmunization.mockRejectedValueOnce(new Error("offline")).mockResolvedValue({ id: "i1" });
    renderPage(<ImmunizationsPage />);
    const record = await screen.findByRole("button", { name: "Record dose" });

    fireEvent.click(record);
    await calledTimes(api.createImmunization, 1);
    await retryWrite();
    await calledTimes(api.createImmunization, 2);

    const [first, retry] = keysOf(api.createImmunization);
    expect(first).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
    expect(retry).toBe(first);
  });

  it("aDefinitiveAnswerDropsTheScheduleDoseKey", async () => {
    // Dose 1 was recorded (response lost), then deleted: the next ✓ on that row replays into the
    // server's 404. That answer must free the row, not 404 on every tap until the page is left.
    api.createImmunization.mockResolvedValue({ id: "i1" });
    renderPage(<ImmunizationsPage />);
    await expectAnAnswerDropsTheKey(api.createImmunization, markFirstDose);
  });

  const recordDose = async () =>
    fireEvent.click(await screen.findByRole("button", { name: "Record dose" }));

  it("aDifferentDoseIsNeverSentUnderTheUnconfirmedDosesKey", async () => {
    // Dose 1 was lost after it may have committed. While it is unconfirmed the card will not send
    // a second request of its own: editing Dose # and pressing Record dose does nothing, and
    // Retry replays dose 1 itself (same dose, same key), so dose 2 can never be answered with
    // dose 1's receipt.
    api.createImmunization.mockRejectedValueOnce(new Error("offline")).mockResolvedValue({ id: "i1" });
    renderPage(<ImmunizationsPage />);
    await recordDose();
    await calledTimes(api.createImmunization, 1);
    fireEvent.change(screen.getByLabelText("Dose #"), { target: { value: "2" } });
    await recordDose();
    await new Promise((resolve) => setTimeout(resolve, 100));
    expect(api.createImmunization).toHaveBeenCalledTimes(1);
    await retryWrite();
    await calledTimes(api.createImmunization, 2);
    const [first, retried] = keysOf(api.createImmunization);
    expect(retried).toBe(first);
    expect(api.createImmunization.mock.calls[1][1]).toMatchObject({ dose_number: 1 });
  });

  it("aRecordDoseCardForAnotherPersonGetsANewKey", async () => {
    // Switching to a person whose doses are already loaded keeps the card mounted — and its
    // fields: same vaccine, same dose #, a different person.
    api.createImmunization.mockRejectedValueOnce(new Error("offline")).mockResolvedValue({ id: "i2" });
    route.activeMember = "m2";
    const { rerender } = renderPage(<ImmunizationsPage />);
    await screen.findByRole("button", { name: "Record dose" }); // Rosa's doses are cached now
    route.activeMember = "m1";
    rerender(<ImmunizationsPage />);
    await recordDose();
    await calledTimes(api.createImmunization, 1);
    route.activeMember = "m2";
    rerender(<ImmunizationsPage />);
    await recordDose();
    await calledTimes(api.createImmunization, 2);
    expect(api.createImmunization.mock.calls[0][1]).toMatchObject({ member_id: "m1" });
    expect(api.createImmunization.mock.calls[1][1]).toMatchObject({ member_id: "m2" });
    expectDifferentKeys(api.createImmunization);
  });

  it("aNewDoseAfterASaveGetsANewKey", async () => {
    api.createImmunization.mockResolvedValue({ id: "i1" });
    renderPage(<ImmunizationsPage />);
    await recordDose();
    await calledTimes(api.createImmunization, 1);
    await recordDose();
    await calledTimes(api.createImmunization, 2);
    expectDifferentKeys(api.createImmunization);
  });

  it("aDefinitiveAnswerDropsTheRecordDoseKey", async () => {
    api.createImmunization.mockResolvedValue({ id: "i1" });
    renderPage(<ImmunizationsPage />);
    await expectAnAnswerDropsTheKey(api.createImmunization, recordDose);
  });

  it("a422KeepsTheImmunizationKey", async () => {
    api.createImmunization.mockResolvedValue({ id: "i1" });
    renderPage(<ImmunizationsPage />);
    await expectAnErrorKeepsTheKey(api.createImmunization, 422, recordDose);
  });

  it("aMarkRetriedAfterA429KeepsItsKey", async () => {
    // The ✓ row's per-target key: a rate-limited retry after a lost tap is still that dose.
    api.createImmunization.mockResolvedValue({ id: "i1" });
    renderPage(<ImmunizationsPage />);
    await expectAnErrorKeepsTheKey(api.createImmunization, 429, markFirstDose);
  });

  it("aVaccinationBookingRetryReusesTheKey", async () => {
    api.createEvent.mockRejectedValueOnce(new Error("offline")).mockResolvedValue({ id: "e1" });
    renderPage(<ImmunizationsPage />);
    const [book] = await screen.findAllByRole("button", { name: /^Schedule / });
    fireEvent.click(book);
    fireEvent.change(dialog().querySelector("#sched-date")!, { target: { value: "2099-01-01" } });
    const form = dialog().querySelector("form")!;

    fireEvent.submit(form);
    await calledTimes(api.createEvent, 1);
    fireEvent.click(await screen.findByRole("button", { name: "Retry" }));
    await calledTimes(api.createEvent, 2);

    const [first, retry] = keysOf(api.createEvent);
    expect(first).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
    expect(retry).toBe(first);
  });

  /** Open the first due dose's Schedule dialog with a date filled in; returns its form. */
  const openBooking = async () => {
    const [book] = await screen.findAllByRole("button", { name: /^Schedule / });
    fireEvent.click(book);
    fireEvent.change(dialog().querySelector("#sched-date")!, { target: { value: "2099-01-01" } });
    return dialog().querySelector("form")!;
  };

  it("aNewBookingAfterASaveGetsANewKey", async () => {
    api.createEvent.mockResolvedValue({ id: "e1" });
    renderPage(<ImmunizationsPage />);
    fireEvent.submit(await openBooking());
    await calledTimes(api.createEvent, 1);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    fireEvent.submit(await openBooking());
    await calledTimes(api.createEvent, 2);
    expectDifferentKeys(api.createEvent);
  });

  it("aSpentBookingIsParkedForReview", async () => {
    api.createEvent.mockRejectedValue(new ApiError(409, "spent", undefined, true));
    renderPage(<ImmunizationsPage />);
    fireEvent.submit(await openBooking());
    await screen.findByRole("alert");
    expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
    expect(api.createEvent).toHaveBeenCalledTimes(1);
  });

  it("a422KeepsTheBookingKey", async () => {
    api.createEvent.mockRejectedValueOnce(new ApiError(422, "date invalid", undefined, true)).mockResolvedValue({ id: "e1" });
    renderPage(<ImmunizationsPage />);
    const form = await openBooking();
    fireEvent.submit(form);
    await screen.findByRole("alert");
    fireEvent.change(dialog().querySelector("#sched-date")!, { target: { value: "2099-01-02" } });
    fireEvent.submit(form);
    await calledTimes(api.createEvent, 2);
    expect(keysOf(api.createEvent)[1]).toBe(keysOf(api.createEvent)[0]);
    expect(api.createEvent.mock.calls[1][1].scheduled_for).toBe("2099-01-02");
  });
});

describe("TreatmentsPage", () => {
  it("aTreatmentRetryReusesTheKey", async () => {
    api.createTreatmentCycle.mockRejectedValueOnce(new Error("offline")).mockResolvedValue({ id: "c1" });
    renderPage(<TreatmentsPage />);

    const [trigger] = await screen.findAllByRole("button", { name: /add treatment/i });
    fireEvent.click(trigger);
    fireEvent.change(within(dialog()).getByLabelText("Regimen"), { target: { value: "FOLFOX" } });
    const submit = within(dialog()).getByRole("button", { name: /add treatment/i }) as HTMLButtonElement;
    await waitFor(() => expect(submit.disabled).toBe(false));

    fireEvent.click(submit);
    await calledTimes(api.createTreatmentCycle, 1);
    await retryWrite();
    await calledTimes(api.createTreatmentCycle, 2);

    const [first, retry] = keysOf(api.createTreatmentCycle);
    expect(first).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
    expect(retry).toBe(first);
  });

  /** Open the create dialog with a regimen typed; returns its submit button. */
  const openTreatment = async () => {
    const [trigger] = await screen.findAllByRole("button", { name: /add treatment/i });
    fireEvent.click(trigger);
    fireEvent.change(within(dialog()).getByLabelText("Regimen"), { target: { value: "FOLFOX" } });
    const submit = within(dialog()).getByRole("button", { name: /add treatment/i }) as HTMLButtonElement;
    // Held until the family's "Private by default" has been read.
    await waitFor(() => expect(submit.disabled).toBe(false));
    return submit;
  };

  it("aNewTreatmentAfterASaveGetsANewKey", async () => {
    api.createTreatmentCycle.mockResolvedValue({ id: "c1" });
    renderPage(<TreatmentsPage />);
    fireEvent.click(await openTreatment());
    await calledTimes(api.createTreatmentCycle, 1);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    fireEvent.click(await openTreatment());
    await calledTimes(api.createTreatmentCycle, 2);
    expectDifferentKeys(api.createTreatmentCycle);
  });

  it("aDefinitiveAnswerDropsTheTreatmentKey", async () => {
    api.createTreatmentCycle.mockResolvedValue({ id: "c1" });
    renderPage(<TreatmentsPage />);
    const submit = await openTreatment();
    await expectAnAnswerDropsTheKey(api.createTreatmentCycle, () => fireEvent.click(submit));
  });

  it("a429KeepsTheTreatmentKey", async () => {
    // treatment.py `_throttle` answers 429 before `reserve` — the key wrote nothing, and the lost
    // first attempt may still have committed.
    api.createTreatmentCycle.mockResolvedValue({ id: "c1" });
    renderPage(<TreatmentsPage />);
    const submit = await openTreatment();
    await expectAnErrorKeepsTheKey(api.createTreatmentCycle, 429, () => fireEvent.click(submit));
  });
});
