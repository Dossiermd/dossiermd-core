import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api";
import { resolvedTimeZone, SCHEDULE_PRESETS } from "@/lib/doseSchedule";
import type { RecapItem } from "@/lib/onboardingRecap";
import type { Member } from "@/lib/types";
import { StarterDirtyContext, StarterRecapContext } from "./contexts";
import { MedicationStep } from "./MedicationStep";

const api = vi.hoisted(() => ({
  addSupplement: vi.fn(),
  searchSupplementCatalog: vi.fn(),
  unitUsage: vi.fn(),
}));
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  api,
}));
vi.mock("@/providers/AuthProvider", async (original) => ({
  ...(await original<typeof import("@/providers/AuthProvider")>()),
  useAuth: () => ({ user: { id: "u1" } }),
}));

const self = { id: "self-1", display_name: "Jamie", is_self: true } as Member;

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date("2026-11-04T12:00:00Z"));
  for (const fn of Object.values(api)) fn.mockReset();
  api.searchSupplementCatalog.mockResolvedValue({ items: [], scope: "full" as const });
  api.unitUsage.mockResolvedValue({ default_private: false });
  api.addSupplement.mockResolvedValue({ id: "med-1" });
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

function renderStep() {
  const onDone = vi.fn();
  const recap = vi.fn<(item: RecapItem) => void>();
  const dirty = vi.fn<(dirty: boolean) => void>();
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <StarterDirtyContext.Provider value={dirty}>
        <StarterRecapContext.Provider value={recap}>
          <MedicationStep familyId="f1" self={self} onDone={onDone} />
        </StarterRecapContext.Provider>
      </StarterDirtyContext.Provider>
    </QueryClientProvider>,
  );
  return { onDone, recap, dirty };
}

const nameInput = () => screen.getByLabelText("Medication") as HTMLInputElement;
const save = () => screen.getByRole("button", { name: /add medication/i }) as HTMLButtonElement;
const settle = () => new Promise((r) => setTimeout(r, 300));

describe("MedicationStep", () => {
  it("keeps Save disabled while the name is empty", () => {
    renderStep();
    expect(save().disabled).toBe(true);
    fireEvent.change(nameInput(), { target: { value: "   " } });
    expect(save().disabled).toBe(true);
    fireEvent.change(nameInput(), { target: { value: "Metformin" } });
    expect(save().disabled).toBe(false);
  });

  it("offers every schedule preset and starts on Once a day", () => {
    renderStep();
    const select = screen.getByLabelText("How often") as HTMLSelectElement;
    expect([...select.options].map((o) => o.text)).toEqual(SCHEDULE_PRESETS.map((p) => p.label));
    expect(select.value).toBe("once");
  });

  it("creates a real medication for the signed-in person with the chosen schedule", async () => {
    const { onDone, recap, dirty } = renderStep();
    await waitFor(() => expect(api.unitUsage).toHaveBeenCalled());
    await settle();
    fireEvent.change(nameInput(), { target: { value: "  Metformin " } });
    fireEvent.change(screen.getByLabelText("How often"), { target: { value: "twice" } });
    await waitFor(() => expect(dirty).toHaveBeenLastCalledWith(true));
    fireEvent.click(save());
    await waitFor(() => expect(onDone).toHaveBeenCalledTimes(1));

    expect(api.addSupplement).toHaveBeenCalledTimes(1);
    const [familyId, body, opts] = api.addSupplement.mock.calls[0];
    expect(familyId).toBe("f1");
    expect(opts).toEqual({ idempotencyKey: expect.any(String) });
    expect(body).toEqual({
      member_id: "self-1",
      kind: "medication",
      name: "Metformin",
      brand: null,
      dose: null,
      dose_unit: null,
      form: null,
      route: null,
      prescriber: null,
      source_url: null,
      nutrients: {},
      supplement_class: "other",
      unii_code: null,
      unii_display: null,
      started_on: "2026-11-04",
      schedule: {
        pattern: "daily",
        every: 1,
        weekdays: [],
        month_day: null,
        cycle_on: null,
        cycle_off: null,
        anchor_date: null,
        slots: [
          { time: "08:00", label: null },
          { time: "20:00", label: null },
        ],
        remind: false,
        tz: resolvedTimeZone(),
      },
      timing: null,
      intake_timing: null,
      is_course: false,
      ended_on: null,
      storage: null,
      exclude_from_processing: false,
    });
    expect(recap).toHaveBeenCalledWith({ kind: "medication", id: "med-1", label: "Metformin", href: "/medications" });
    expect(dirty).toHaveBeenLastCalledWith(false);
  });

  it("saves as hidden from processing when the space's default could not be read (fails closed)", async () => {
    api.unitUsage.mockRejectedValue(new Error("offline"));
    const { onDone } = renderStep();
    await waitFor(() => expect(api.unitUsage).toHaveBeenCalled());
    await settle();
    fireEvent.change(nameInput(), { target: { value: "Ramipril" } });
    fireEvent.click(save());
    await waitFor(() => expect(onDone).toHaveBeenCalled());
    expect(api.addSupplement.mock.calls[0][1].exclude_from_processing).toBe(true);
  });

  it("keeps a new medication private when the space's default is private", async () => {
    api.unitUsage.mockResolvedValue({ default_private: true });
    const { onDone } = renderStep();
    await waitFor(() => expect(api.unitUsage).toHaveBeenCalled());
    await settle();
    fireEvent.change(nameInput(), { target: { value: "Ramipril" } });
    fireEvent.click(save());
    await waitFor(() => expect(onDone).toHaveBeenCalled());
    expect(api.addSupplement.mock.calls[0][1].exclude_from_processing).toBe(true);
  });

  it("carries a picked catalogue item's dose, form, class and code", async () => {
    api.searchSupplementCatalog.mockResolvedValue({ items: [
      { name: "Metformin", default_dose: 500, default_unit: "mg", form: "tablet", category: "other", unii: "9100L32L2N" },
    ], scope: "full" as const });
    const { onDone } = renderStep();
    fireEvent.change(nameInput(), { target: { value: "Metformin" } });
    await waitFor(() =>
      expect(api.searchSupplementCatalog).toHaveBeenCalledWith("f1", "Metformin", "medication", expect.anything()),
    );
    await settle();
    fireEvent.click(save());
    await waitFor(() => expect(onDone).toHaveBeenCalled());
    expect(api.addSupplement.mock.calls[0][1]).toMatchObject({
      name: "Metformin", dose: 500, dose_unit: "mg", form: "tablet", supplement_class: "other",
      unii_code: "9100L32L2N", unii_display: "Metformin",
    });
  });

  it("shows the server's message on a 4xx and keeps what was typed", async () => {
    api.addSupplement.mockRejectedValue(new ApiError(422, "That name is too long."));
    const { onDone, recap } = renderStep();
    fireEvent.change(nameInput(), { target: { value: "Metformin" } });
    fireEvent.change(screen.getByLabelText("How often"), { target: { value: "thrice" } });
    fireEvent.click(save());
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("That name is too long.");
    expect(nameInput().value).toBe("Metformin");
    expect((screen.getByLabelText("How often") as HTMLSelectElement).value).toBe("thrice");
    expect(onDone).not.toHaveBeenCalled();
    expect(recap).not.toHaveBeenCalled();
  });
});
