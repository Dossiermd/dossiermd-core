import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { resolvedBand } from "@/test/measurementSummaryFixtures";
import type { Member } from "@/lib/types";
import { ChooseRangeButton } from "./ChooseRangeButton";

const role = vi.hoisted(() => ({ canEdit: true }));
vi.mock("@/lib/roles", () => ({ useUnitRole: () => ({ canEdit: role.canEdit }) }));
vi.mock("@/providers/AuthProvider", () => ({ useAuth: () => ({ user: { is_demo: false } }) }));
vi.mock("@/lib/api", () => ({
  ApiError: class ApiError extends Error {},
  api: { setMetricRange: vi.fn(), deleteMetricRange: vi.fn() },
}));

const member = { id: "m1", display_name: "Alex", is_self: true } as Member;
const suggestion = resolvedBand("mmol/L", { low: 3.9, high: 7.8 });

function show(suggested: Parameters<typeof ChooseRangeButton>[0]["suggested"]) {
  const qc = new QueryClient();
  render(
    <QueryClientProvider client={qc}>
      <ChooseRangeButton familyId="f" member={member} metric="blood_glucose" unit="mmol/L" suggested={suggested} />
    </QueryClientProvider>,
  );
}

describe("ChooseRangeButton", () => {
  beforeEach(() => {
    role.canEdit = true;
  });

  it("offers 'Choose a range' to a writer and opens the editor pre-filled from the suggestion", () => {
    show(suggestion);
    fireEvent.click(screen.getByRole("button", { name: "Choose a range" }));
    expect(screen.getByRole("dialog")).toBeTruthy();
    expect((screen.getByLabelText(/Low/) as HTMLInputElement).value).toBe("3.9");
    expect(screen.getByRole("button", { name: "Use suggested range" })).toBeTruthy();
  });

  it("is offered for a one-sided suggestion, and the editor it opens states that suggestion", () => {
    show(resolvedBand("mmol/L", { high: 7.8 }));
    fireEvent.click(screen.getByRole("button", { name: "Choose a range" }));
    expect(screen.getByText(/^Suggested: ≤ 7\.8 mmol\/L — General adult reference\./)).toBeTruthy();
  });

  it("is hidden from a read-only viewer", () => {
    role.canEdit = false;
    show(suggestion);
    expect(screen.queryByRole("button", { name: "Choose a range" })).toBeNull();
  });

  it("renders nothing without a suggestion", () => {
    show(null);
    expect(screen.queryByRole("button", { name: "Choose a range" })).toBeNull();
  });
});
