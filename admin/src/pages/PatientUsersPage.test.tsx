import { act } from "react";
import { createRoot } from "react-dom/client";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import { toast } from "@/components/Toast";
import { api } from "@/lib/api";
import { useRoleAtLeast } from "@/providers/AuthProvider";
import type { PatientUser } from "@/lib/types";
import { useLoad } from "@/lib/useLoad";
import { PatientUsersPage } from "./PatientUsersPage";

vi.mock("@/lib/useLoad", () => ({ useLoad: vi.fn() }));
vi.mock("@/providers/AuthProvider", () => ({ useRoleAtLeast: vi.fn(() => false) }));
vi.mock("@/lib/api", () => ({ api: { erasePatient: vi.fn() }, ApiError: class extends Error {} }));
vi.mock("@/components/OwnerlessFamilies", () => ({ OwnerlessFamilies: () => null }));
vi.mock("@/components/Toast", () => ({ toast: vi.fn() }));
const stepUp = vi.hoisted(() =>
  vi.fn((_purpose: string, _target: string, _action: string, mutate: (r: string) => Promise<unknown>) =>
    mutate("receipt-1"),
  ),
);
vi.mock("@/components/OperatorStepUp", () => ({ useStepUp: () => stepUp }));


const user: PatientUser = {
  id: "patient-1",
  display_name: "Alex",
  email: "alex@example.test",
  email_verified: false,
  is_active: true,
  is_superuser: false,
  created_at: "2026-10-04T12:00:00Z",
};

function renderUser(email_verified: boolean) {
  vi.mocked(useLoad).mockReturnValue({
    data: [{ ...user, email_verified }],
    loading: false,
    error: null,
    reload: vi.fn(),
  });
  return renderToStaticMarkup(<PatientUsersPage />);
}

describe("PatientUsersPage email verification", () => {
  it("shows Unverified next to an unverified email", () => {
    const html = renderUser(false);
    const emailLine = html.match(/alex@example\.test.*?<\/div>/)?.[0];

    expect(emailLine).toContain("alex@example.test");
    expect(emailLine).toContain("Unverified");
  });

  it("does not show an Unverified tag for a verified user", () => {
    const html = renderUser(true);

    expect(html).toContain("alex@example.test");
    expect(html).not.toContain("Unverified");
  });
});


it("shows ownerless family ids in the accepted erase result", async () => {
  vi.mocked(useRoleAtLeast).mockReturnValue(true);
  vi.mocked(useLoad).mockReturnValue({
    data: [user], loading: false, error: null, reload: vi.fn(),
  });
  vi.mocked(api.erasePatient).mockResolvedValue({
    request_id: "erase-request-1", ownerless_families: ["family-1", "family-2"],
  });
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  try {
    await act(async () => root.render(<PatientUsersPage />));
    const liveRegion = container.querySelector('[role="status"]');
    expect(liveRegion).not.toBeNull();
    expect(liveRegion?.textContent).toBe("");
    const eraseButton = Array.from(container.querySelectorAll("button"))
      .find((button) => button.textContent === "Erase account")!;
    await act(async () => eraseButton.click());
    const reason = container.querySelector<HTMLTextAreaElement>("#erase-reason")!;
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")!.set!.call(reason, "Test erasure");
      reason.dispatchEvent(new Event("input", { bubbles: true }));
    });
    await act(async () => reason.closest("form")!.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true })));
    const result = container.querySelector('[role="status"]');
    expect(result).toBe(liveRegion);
    expect(result?.textContent).not.toContain("Deletion accepted");
    expect(toast).toHaveBeenCalledExactlyOnceWith("Deletion accepted · request erase-request-1");
    expect(result?.textContent).toContain("Families without an owner: family-1, family-2");
    // Erasure asks for its own confirmation, never a deactivation one.
    expect(stepUp).toHaveBeenCalledWith("patient_erase", "patient-1", "delete this account", expect.any(Function));
    expect(api.erasePatient).toHaveBeenCalledWith("patient-1", { reason: "Test erasure" }, "receipt-1");
  } finally {
    await act(async () => root.unmount());
    container.remove();
    vi.mocked(useRoleAtLeast).mockReturnValue(false);
    Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: false });
  }
});
