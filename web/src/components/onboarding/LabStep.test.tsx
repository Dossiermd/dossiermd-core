import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api";
import { onboardingRangeNote } from "@/lib/labs";
import type { RecapItem } from "@/lib/onboardingRecap";
import type { LabCatalog, Member } from "@/lib/types";
import { StarterDirtyContext, StarterRecapContext } from "./contexts";
import { LabStep } from "./LabStep";

const api = vi.hoisted(() => ({
  getLabCatalog: vi.fn(),
  createLabPanel: vi.fn(),
  unitUsage: vi.fn(),
}));
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  api,
}));
vi.mock("@/lib/featureFlags", async (importOriginal) => {
  const { openReadGate } = await import("@/test/openReadGate");
  const gate = openReadGate("f1", "u1");
  return { ...await importOriginal<typeof import("@/lib/featureFlags")>(), useFeatureFlags: () => () => true, useFeatureReadGate: () => gate };
});
vi.mock("@/providers/AuthProvider", async (original) => ({
  ...(await original<typeof import("@/providers/AuthProvider")>()),
  useAuth: () => ({ user: { id: "u1" } }),
}));

const self = { id: "self-1", display_name: "Jamie", is_self: true } as Member;
const catalog = {
  analytes: [
    { key: "hba1c", label: "HbA1c", unit: "%", ref_low: 4, ref_high: 5.6, category: "diabetes" },
    { key: "potassium", label: "Potassium", unit: "mmol/L", ref_low: 3.5, ref_high: 5.1, category: "renal" },
  ],
  panels: [],
} as unknown as LabCatalog;

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date("2026-11-04T12:00:00Z"));
  for (const fn of Object.values(api)) fn.mockReset();
  api.getLabCatalog.mockResolvedValue(catalog);
  api.createLabPanel.mockResolvedValue({ id: "panel-1" });
  api.unitUsage.mockResolvedValue({ default_private: false });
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
          <LabStep familyId="f1" self={self} onDone={onDone} />
        </StarterRecapContext.Provider>
      </StarterDirtyContext.Provider>
    </QueryClientProvider>,
  );
  return { onDone, recap, dirty };
}

const nameInput = () => screen.getByLabelText("Test name") as HTMLInputElement;
const valueInput = () => screen.getByLabelText("Result") as HTMLInputElement;
const unitInput = () => screen.getByLabelText("Unit") as HTMLInputElement;
const save = () => screen.getByRole("button", { name: /save result/i }) as HTMLButtonElement;
const usageLoaded = async () => {
  await waitFor(() => expect(api.unitUsage).toHaveBeenCalled());
  await new Promise((r) => setTimeout(r, 0));
};
const type = (el: HTMLElement, value: string) => fireEvent.change(el, { target: { value } });

describe("LabStep", () => {
  it("points to the full report for later", () => {
    renderStep();
    expect(screen.getByText("You can add the full report later from Labs.")).toBeTruthy();
  });

  it("keeps Save disabled until there is a name and a numeric value", async () => {
    renderStep();
    expect(save().disabled).toBe(true);
    type(nameInput(), "HbA1c");
    expect(save().disabled).toBe(true);
    type(valueInput(), "abc");
    expect(save().disabled).toBe(true);
    expect(screen.getByRole("alert").textContent).toContain("Enter a number");
    type(valueInput(), "6,2");
    expect(save().disabled).toBe(false);
    type(nameInput(), "  ");
    expect(save().disabled).toBe(true);
  });

  it("saves one listed analyte as a one-result panel for the signed-in person", async () => {
    const { onDone, recap, dirty } = renderStep();
    await waitFor(() => expect(api.getLabCatalog).toHaveBeenCalled());
    await new Promise((r) => setTimeout(r, 0));
    await usageLoaded();
    type(nameInput(), "HbA1c");
    expect(unitInput().value).toBe("%");
    type(valueInput(), "6,2");
    await waitFor(() => expect(dirty).toHaveBeenLastCalledWith(true));
    fireEvent.click(save());
    await waitFor(() => expect(onDone).toHaveBeenCalledTimes(1));

    const [familyId, body, opts] = api.createLabPanel.mock.calls[0];
    expect(familyId).toBe("f1");
    expect(opts).toEqual({ idempotencyKey: expect.any(String) });
    expect(body).toEqual({
      member_id: "self-1",
      panel_type: "custom",
      panel_name: "HbA1c",
      collected_on: "2026-11-04",
      fasting: false,
      exclude_from_processing: false,
      results: [{ analyte: "hba1c", value: 6.2, unit: "%", ref_low: 4, ref_high: 5.6, ref_source: "suggested" }],
    });
    expect(recap).toHaveBeenCalledWith({ kind: "lab", id: "panel-1", label: "HbA1c 6,2 %", href: "/labs" });
    expect(dirty).toHaveBeenLastCalledWith(false);
  });

  it("saves as hidden from processing when the space's default could not be read (fails closed)", async () => {
    api.unitUsage.mockRejectedValue(new Error("offline"));
    const { onDone } = renderStep();
    await usageLoaded();
    type(nameInput(), "Anti-Xa level");
    type(valueInput(), "0.7");
    fireEvent.click(save());
    await waitFor(() => expect(onDone).toHaveBeenCalled());
    expect(api.createLabPanel.mock.calls[0][1].exclude_from_processing).toBe(true);
  });

  it("saves an unlisted analyte under a slug with no reference range", async () => {
    const { onDone } = renderStep();
    await usageLoaded();
    type(nameInput(), "Anti-Xa level");
    type(valueInput(), "0.7");
    type(unitInput(), "IU/mL");
    fireEvent.click(save());
    await waitFor(() => expect(onDone).toHaveBeenCalled());
    expect(api.createLabPanel.mock.calls[0][1]).toEqual({
      member_id: "self-1",
      panel_type: "custom",
      panel_name: "Anti-Xa level",
      collected_on: "2026-11-04",
      fasting: false,
      exclude_from_processing: false,
      results: [{ analyte: "anti_xa_level", value: 0.7, unit: "IU/mL" }],
    });
  });

  it("does not send the catalogue range for a unit it was not written in", async () => {
    const { onDone } = renderStep();
    await waitFor(() => expect(api.getLabCatalog).toHaveBeenCalled());
    await new Promise((r) => setTimeout(r, 0));
    type(nameInput(), "HbA1c");
    type(unitInput(), "mmol/mol");
    type(valueInput(), "42");
    fireEvent.click(save());
    await waitFor(() => expect(onDone).toHaveBeenCalled());
    expect(api.createLabPanel.mock.calls[0][1].results).toEqual([{ analyte: "hba1c", value: 42, unit: "mmol/mol" }]);
  });

  it("previews the flag against the suggested range only — never critical from the catalogue", async () => {
    renderStep();
    await waitFor(() => expect(api.getLabCatalog).toHaveBeenCalled());
    await new Promise((r) => setTimeout(r, 0));
    type(nameInput(), "HbA1c");
    type(valueInput(), "6");
    expect(screen.getByText("High")).toBeTruthy();
    type(valueInput(), "5");
    expect(screen.getByText("Normal")).toBeTruthy();
    type(nameInput(), "Potassium");
    type(valueInput(), "7");
    expect(screen.getByText("High")).toBeTruthy();
    expect(screen.queryByText("Critical high")).toBeNull();
  });

  it("shows the suggested range it will save and sends it as suggested", async () => {
    const { onDone } = renderStep();
    await waitFor(() => expect(api.getLabCatalog).toHaveBeenCalled());
    await new Promise((r) => setTimeout(r, 0));
    type(nameInput(), "Potassium");
    type(valueInput(), "4.2");
    expect(screen.getByText(onboardingRangeNote("3.5–5.1", "mmol/L"))).toBeTruthy();
    fireEvent.click(save());
    await waitFor(() => expect(onDone).toHaveBeenCalled());
    expect(api.createLabPanel.mock.calls[0][1].results).toEqual([
      { analyte: "potassium", value: 4.2, unit: "mmol/L", ref_low: 3.5, ref_high: 5.1, ref_source: "suggested" },
    ]);
  });

  it("shows no suggestion and sends no source when no range applies", async () => {
    const { onDone } = renderStep();
    await waitFor(() => expect(api.getLabCatalog).toHaveBeenCalled());
    await new Promise((r) => setTimeout(r, 0));
    type(nameInput(), "HbA1c");
    type(unitInput(), "mmol/mol");
    type(valueInput(), "42");
    expect(screen.queryByText(/Suggested range/)).toBeNull();
    fireEvent.click(save());
    await waitFor(() => expect(onDone).toHaveBeenCalled());
    expect(api.createLabPanel.mock.calls[0][1].results[0]).not.toHaveProperty("ref_source");
  });

  it("shows the server's message on a 4xx and keeps what was typed", async () => {
    api.createLabPanel.mockRejectedValue(new ApiError(422, "That date is not valid."));
    const { onDone, recap } = renderStep();
    type(nameInput(), "Anti-Xa level");
    type(valueInput(), "0.7");
    type(unitInput(), "IU/mL");
    fireEvent.click(save());
    const alert = await screen.findByText(/That date is not valid\./);
    expect(alert).toBeTruthy();
    expect(nameInput().value).toBe("Anti-Xa level");
    expect(valueInput().value).toBe("0.7");
    expect(unitInput().value).toBe("IU/mL");
    expect(onDone).not.toHaveBeenCalled();
    expect(recap).not.toHaveBeenCalled();
  });
});
