import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { api } from "@/lib/api";
import type { Member } from "@/lib/types";
vi.mock("@/providers/AuthProvider", () => ({ useAuth: () => ({ user: { id: "u", is_demo: false, hidden_features: [] } }) }));
vi.mock("@/providers/UnitProvider", () => ({ useUnit: () => ({ activeUnit: { id: "f" } }) }));
vi.mock("@/lib/memberRoute", () => ({ useMemberRoute: () => ({ activeMember: "m" }) }));
vi.mock("@/lib/roles", () => ({ useUnitRole: () => ({ canEdit: true }) }));
const member = { id: "m", display_name: "Maya", is_self: true, sex: "female", birth_year: 1990 } as Member;
const valid = [["6,2", 6.2], ["6.2", 6.2], [" 6,2 ", 6.2], [",5", .5], [".5", .5], ["6,", 6], ["6.", 6], ["1,234", 1.234]] as const;
const invalid = ["1,234,567", "1.234,5", "1,234.5", "1 234", "1\u00a0234", "1\u202f234", "1'234", "6,,2", "6..2", "1e3", "1E-7", "0x10", "NaN", "Infinity", "+", ",", "−6", "６.２"];
function mount(node: React.ReactNode, data: [unknown[], unknown][] = []) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity }, mutations: { retry: false } } });
  qc.setQueryData(["members", "f"], [member]);
  for (const [key, value] of data) qc.setQueryData(key, value);
  // Keep the captured save separate from subsequent reads of this fictional fixture.
  vi.spyOn(qc, "invalidateQueries").mockResolvedValue();
  return render(<QueryClientProvider client={qc}><MemoryRouter>{node}</MemoryRouter></QueryClientProvider>);
}
function replace(label: string, raw: string) {
  const field = screen.getByLabelText(label, { exact: true });
  fireEvent.change(field, { target: { value: raw } }); fireEvent.blur(field);
  expect((field as HTMLInputElement).value).toBe(raw);
  return field;
}
function submit(label: string) { fireEvent.submit(screen.getByRole("button", { name: label }).closest("form")!); }
beforeEach(() => { vi.useFakeTimers({ toFake: ["Date"] }); vi.setSystemTime(new Date("2026-10-19T08:05:00Z")); });
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.useRealTimers(); });

import { SocialHistoryCard } from "./SocialHistoryCard";
// DECIMAL_FORM_CASE D16.cigarettes
// DECIMAL_FORM_CASE D16.years
// DECIMAL_FORM_CASE D16.alcohol
it.each([["Cigarettes / day", "cigarettes_per_day"], ["Years smoked", "smoking_years"], ["Alcohol (units / week)", "alcohol_units_per_week"]])("%s commaAndDotReachTheRealSave / malformedNonblankBlocksTheRealSave", async (label, key) => {
  const save = vi.spyOn(api, "putSocialHistory").mockResolvedValue({} as never);
  for (const [raw, number] of [...valid, ["", null] as const, ["0", 0] as const]) {
    mount(<SocialHistoryCard familyId="f" member={member} />, [[["social-history", "f", "m"], { smoking_status: "current", drug_use_notes: "Private fictional note" }]]);
    fireEvent.click(screen.getByRole("button", { name: "Edit social history for Maya" }));
    for (const bad of raw === valid[0][0] ? invalid : []) {
      const field = replace(label, bad); submit("Save");
      expect(field.getAttribute("aria-invalid")).toBe("true"); expect(save).toHaveBeenCalledTimes(0);
    }
    replace(label, raw); submit("Save");
    await waitFor(() => expect(save).toHaveBeenCalledOnce());
    expect(save.mock.calls[0]).toEqual(["f", "m", expect.objectContaining({ [key]: number, drug_use_notes: "Private fictional note" })]);
    cleanup(); save.mockClear();
  }
});

// The alcohol hint names the instrument the core catalog serves (AUDIT-C), not one only
// another edition offers.
it("points the alcohol hint at the AUDIT-C", () => {
  mount(<SocialHistoryCard familyId="f" member={member} />, [[["social-history", "f", "m"], { smoking_status: "never" }]]);
  fireEvent.click(screen.getByRole("button", { name: "Edit social history for Maya" }));
  expect(screen.getByText(/The AUDIT-C questionnaire on the Assessments page/)).toBeTruthy();
});
