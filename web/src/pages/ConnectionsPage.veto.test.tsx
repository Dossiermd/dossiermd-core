import { QueryClientProvider, type QueryClient } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { toast } from "sonner";
import { afterEach, describe, expect, it, vi } from "vitest";
import { api, ApiError, NetworkError } from "@/lib/api";
import { createQueryClient } from "@/lib/queryClient";
import type { Schemas } from "@/lib/schema";
import { IncomingBreakGlassCard } from "@/pages/ConnectionsPage";
import { UnitContext } from "@/providers/UnitProvider";
import type { Unit } from "@/lib/types";

const unit: Unit = { id: "fam_demo", name: "Demo family", is_personal: false, role: "owner" };

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

/**
 * The break-glass veto (web half; twin of iOS `declineBreakGlass` / `incomingBreakGlassRows` in
 * ios/DossierMD/Screens/BreakGlassPanel.swift, and Android BreakGlassPanel.kt). A 200 from the
 * veto is not a decline: on a request that is no longer pending the server is a no-op and answers
 * with the stored status (app/services/breakglass.py). `released` means the grantee already has
 * the report — saying "Request declined" there is a false reassurance on a privacy control.
 *
 * `vetoBreakGlassRequest` does not match the harness's mutation echo (.storybook/vitest.setup.ts),
 * so it is stubbed with vi.spyOn like the reads. jest-dom is not registered: plain checks.
 */

const TOO_LATE = "This request was already released — it could not be declined.";
const STILL_PENDING = "Couldn't decline — the request is still pending.";

let qc: QueryClient | null = null;

const breakGlassRequest = (
  overrides: Partial<Schemas["BreakGlassRequestOut"]> = {},
): Schemas["BreakGlassRequestOut"] => ({
  id: "req-1",
  created_at: "2026-09-24T08:00:00Z",
  grant_id: "grant-1",
  include_private: false,
  member_id: "mem_self",
  member_name: "Jane Doe",
  requester_family_name: "Smith family",
  status: "pending",
  veto_deadline: "2026-09-25T08:00:00Z",
  ...overrides,
});

function renderCard() {
  qc = createQueryClient();
  return render(
    <QueryClientProvider client={qc}>
      {/* The card reads the role (a viewer sees requests about them without Decline). */}
      <UnitContext.Provider value={{ units: [unit], activeUnit: unit, setActiveUnitId: () => {} }}>
        <IncomingBreakGlassCard familyId="fam_demo" />
      </UnitContext.Provider>
    </QueryClientProvider>,
  );
}

afterEach(() => {
  cleanup();
  qc?.clear();
  qc = null;
  vi.clearAllMocks();
  vi.restoreAllMocks();
});

describe("IncomingBreakGlassCard: what the veto's answer means", () => {
  it("aVetoAnsweredReleasedSaysItCameTooLate", async () => {
    const released = breakGlassRequest({
      status: "released",
      released_at: "2026-09-24T09:00:00Z",
    });
    // The re-read after the veto sees the request released — it must not vanish like a decline.
    vi.spyOn(api, "listBreakGlassRequests")
      .mockResolvedValueOnce([breakGlassRequest()])
      .mockResolvedValue([released]);
    const veto = vi.spyOn(api, "vetoBreakGlassRequest").mockResolvedValue(released);
    renderCard();

    fireEvent.click(await screen.findByRole("button", { name: "Decline" }));

    await waitFor(() => expect(toast.error).toHaveBeenCalledWith(TOO_LATE));
    expect(veto).toHaveBeenCalledWith("fam_demo", "req-1");
    expect(toast.success).not.toHaveBeenCalled();
    // The row stays, says it came too late, and offers no Decline (nothing is left to decline).
    await waitFor(() => expect(screen.getByText(/^Released /)).toBeTruthy());
    expect(screen.getByText(TOO_LATE)).toBeTruthy();
    expect(screen.getByText(/Jane Doe/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Decline" })).toBeNull();
  });

  it("aVetoAnsweredVetoedIsDeclined", async () => {
    vi.spyOn(api, "listBreakGlassRequests")
      .mockResolvedValueOnce([breakGlassRequest()])
      .mockResolvedValue([breakGlassRequest({ status: "vetoed" })]);
    vi.spyOn(api, "vetoBreakGlassRequest").mockResolvedValue(
      breakGlassRequest({ status: "vetoed" }),
    );
    renderCard();

    fireEvent.click(await screen.findByRole("button", { name: "Decline" }));

    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Request declined"));
    expect(toast.error).not.toHaveBeenCalled();
    await waitFor(() => expect(screen.queryByRole("button", { name: "Decline" })).toBeNull());
    expect(screen.queryByText(TOO_LATE)).toBeNull();
  });

  it("aVetoAnsweredPendingSaysStillPending", async () => {
    vi.spyOn(api, "listBreakGlassRequests").mockResolvedValue([breakGlassRequest()]);
    vi.spyOn(api, "vetoBreakGlassRequest").mockResolvedValue(breakGlassRequest());
    renderCard();

    fireEvent.click(await screen.findByRole("button", { name: "Decline" }));

    await waitFor(() => expect(toast.error).toHaveBeenCalledWith(STILL_PENDING));
    expect(toast.success).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "Decline" })).toBeTruthy();
  });

  it("aVetoWhoseAnswerWasLostKeepsTheRowAndSaysItIsStillPending", async () => {
    // No answer is not a decline: the veto may not have landed, and the request runs on toward
    // its release. The row must say so where it stays — not only in a toast that has gone — and
    // the list is re-read, as after every Decline on Android and iOS.
    const list = vi.spyOn(api, "listBreakGlassRequests").mockResolvedValue([breakGlassRequest()]);
    vi.spyOn(api, "vetoBreakGlassRequest").mockRejectedValue(
      new NetworkError("Can't reach DossierMD. You may be offline."),
    );
    renderCard();

    fireEvent.click(await screen.findByRole("button", { name: "Decline" }));

    await waitFor(() => expect(toast.error).toHaveBeenCalledWith(STILL_PENDING));
    await waitFor(() => expect(screen.getByText(STILL_PENDING)).toBeTruthy());
    await waitFor(() => expect(list).toHaveBeenCalledTimes(2));
    expect(toast.success).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "Decline" })).toBeTruthy();
    // Its own retry sends the veto again.
    fireEvent.click(screen.getByRole("button", { name: /^Try again/ }));
    await waitFor(() => expect(api.vetoBreakGlassRequest).toHaveBeenCalledTimes(2));
  });

  it("aVetoThatFailedThenReleasedSaysItCameTooLate", async () => {
    // The veto's answer was a 503 (it never said `released`), and the re-read finds the request
    // released. It must not vanish exactly as a Decline that worked does.
    vi.spyOn(api, "listBreakGlassRequests")
      .mockResolvedValueOnce([breakGlassRequest()])
      .mockResolvedValue([
        breakGlassRequest({ status: "released", released_at: "2026-09-24T09:00:00Z" }),
      ]);
    vi.spyOn(api, "vetoBreakGlassRequest").mockRejectedValue(
      new ApiError(503, "Service unavailable"),
    );
    renderCard();

    fireEvent.click(await screen.findByRole("button", { name: "Decline" }));

    await waitFor(() => expect(screen.getByText(/^Released /)).toBeTruthy());
    expect(screen.getByText(TOO_LATE)).toBeTruthy();
    expect(screen.getByText(/Jane Doe/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Decline" })).toBeNull();
    expect(screen.queryByText(STILL_PENDING)).toBeNull();
    expect(toast.success).not.toHaveBeenCalled();
  });
});
