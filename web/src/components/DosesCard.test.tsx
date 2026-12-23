import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { toast } from "sonner";
import type { Member } from "@/lib/types";
import { DosesCard } from "./DosesCard";
import { INVALID_DECIMAL_FORMS, VALID_DECIMAL_FORMS } from "@/test/decimalForms";
import { DECIMAL_HINT, setUserTimeZone, today } from "@/lib/utils";

const state = vi.hoisted(() => ({
  listDoses: vi.fn(),
  createDose: vi.fn(),
}));

vi.mock("@/lib/api", () => ({
  sessionEpoch: () => 0, LOCAL_PHI_CLEARED_EVENT: "dm-local-phi-cleared", ApiError: class ApiError extends Error {},
  api: { listDoses: state.listDoses, createDose: state.createDose, deleteDose: vi.fn() },
}));
vi.mock("@/providers/AuthProvider", () => ({ useAuth: () => ({ user: { id: "u1" } }) }));
vi.mock("@/lib/roles", () => ({ useUnitRole: () => ({ canEdit: true }) }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

// The free-text dose logger lives only on the person page / condition hub (spec
// Quick add logs tracked items through
// QuickDoseDialog). DosesCard opens it from its own trigger; nothing else controls it.

const mia = { id: "m1", display_name: "Mia" } as Member;

function renderCard() {
  const qc = new QueryClient({
    defaultOptions: { mutations: { retry: false }, queries: { retry: false } },
  });
  render(
    <QueryClientProvider client={qc}>
      <DosesCard familyId="f1" member={mia} />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  state.listDoses.mockResolvedValue([]);
  state.createDose.mockResolvedValue({ id: "dose" });
});

afterEach(() => {
  cleanup();
  state.listDoses.mockReset();
  state.createDose.mockReset();
  vi.mocked(toast.success).mockReset();
});

describe("DosesCard", () => {
  it("reads the date and time in the account zone", async () => {
    setUserTimeZone("Pacific/Auckland");
    try {
      const user = userEvent.setup();
      renderCard();
      await user.click(await screen.findByRole("button", { name: "Log dose" }));
      const dialog = screen.getByRole("dialog", { name: "Log a dose" });
      expect((within(dialog).getByLabelText("Date") as HTMLInputElement).value).toBe(today());
      await user.type(within(dialog).getByLabelText("Name"), "Ibuprofen");
      fireEvent.change(within(dialog).getByLabelText("Date"), { target: { value: "2026-09-07" } });
      fireEvent.change(within(dialog).getByLabelText("Time"), { target: { value: "08:30" } });
      await user.click(within(dialog).getByRole("button", { name: "Log dose" }));
      await waitFor(() => expect(state.createDose).toHaveBeenCalledTimes(1));
      expect(state.createDose.mock.calls[0][1].taken_at).toBe("2026-09-06T20:30:00.000Z");
    } finally { setUserTimeZone(null); }
  });

  it("opens its Log dose dialog, logs for the person, and starts fresh each time", async () => {
    const user = userEvent.setup();
    renderCard();
    expect(await screen.findByText(/No doses logged\./)).toBeTruthy();

    await user.click(screen.getByRole("button", { name: "Log dose" }));
    let dialog = screen.getByRole("dialog", { name: "Log a dose" });
    await user.type(within(dialog).getByLabelText("Name"), "Ibuprofen");
    await user.click(within(dialog).getByRole("button", { name: "Log dose" }));

    await waitFor(() => expect(state.createDose).toHaveBeenCalledTimes(1));
    expect(state.createDose.mock.calls[0][0]).toBe("f1");
    expect(state.createDose.mock.calls[0][1]).toMatchObject({
      member_id: "m1",
      name: "Ibuprofen",
      source: "manual",
    });
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Dose logged"));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    // Reopening starts from a blank form, not the last dose.
    await user.click(screen.getByRole("button", { name: "Log dose" }));
    dialog = screen.getByRole("dialog", { name: "Log a dose" });
    expect((within(dialog).getByLabelText("Name") as HTMLInputElement).value).toBe("");
  });
});

// DECIMAL_FORM_CASE D08.amount
describe("ad-hoc dose decimal real saves", () => {
  async function openDose() {
    renderCard();
    await userEvent.setup().click(screen.getByRole("button", { name: "Log dose" }));
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Synthetic insulin" } });
    fireEvent.change(screen.getByLabelText("Date"), { target: { value: "2026-10-01" } });
    fireEvent.change(screen.getByLabelText("Time"), { target: { value: "08:05" } });
  }
  // No edit/prefill path: the one-off logger starts blank, and the existing reopen test pins reset.
  it.each(VALID_DECIMAL_FORMS)("commaAndDotReachTheRealSave %j", async (raw, expected) => {
    await openDose();
    const field = screen.getByLabelText("Amount");
    expect(field).toHaveProperty("value", "");
    fireEvent.change(field, { target: { value: raw } }); fireEvent.blur(field);
    expect(field).toHaveProperty("value", raw);
    expect(field.getAttribute("aria-describedby")!.split(" ").map((id) => document.getElementById(id)?.textContent)).toContain(DECIMAL_HINT);
    fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Log dose" }));
    await waitFor(() => expect(state.createDose).toHaveBeenCalledTimes(1));
    expect(state.createDose.mock.calls[0][1]).toMatchObject({ member_id: "m1", kind: "insulin",
      name: "Synthetic insulin", amount: expected, unit: "units", source: "manual",
      taken_at: new Date("2026-10-01T08:05:00").toISOString() });
    expect(state.createDose.mock.calls[0][2].idempotencyKey).toEqual(expect.any(String));
  });
  it("malformedNonblankBlocksTheRealSave and correction retains the rest of the draft", async () => {
    await openDose();
    const field = screen.getByLabelText("Amount");
    for (const raw of [...INVALID_DECIMAL_FORMS, "0", "-0.5"]) {
      fireEvent.change(field, { target: { value: raw } }); fireEvent.blur(field);
      fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Log dose" }));
      expect(field).toHaveProperty("value", raw);
      expect(field.getAttribute("aria-invalid")).toBe("true");
      expect(state.createDose).not.toHaveBeenCalled();
    }
    fireEvent.change(field, { target: { value: "6,2" } });
    fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Log dose" }));
    await waitFor(() => expect(state.createDose).toHaveBeenCalledTimes(1));
    expect(state.createDose.mock.calls[0][1]).toMatchObject({ name: "Synthetic insulin", amount: 6.2 });
  });
  it("blankKeepsExistingMeaning", async () => {
    await openDose();
    fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Log dose" }));
    await waitFor(() => expect(state.createDose).toHaveBeenCalledTimes(1));
    expect(state.createDose.mock.calls[0][1].amount).toBeNull();
  });
});
