import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, expect, it, vi } from "vitest";
import { toast } from "@/components/Toast";
import { AuditPage } from "./AuditPage";

const mocks = vi.hoisted(() => ({
  role: "support",
  api: {
    auditRetention: vi.fn(),
    listAudit: vi.fn().mockResolvedValue([]),
    setAuditRetention: vi.fn(),
    pruneAuditNow: vi.fn(),
  },
  toast: vi.fn(),
  stepUp: vi.fn(),
}));
vi.mock("@/components/OperatorStepUp", () => ({ useStepUp: () => mocks.stepUp }));
vi.mock("@/lib/api", () => ({ api: mocks.api, ApiError: class extends Error {} }));
vi.mock("@/components/AdminShell", () => ({ PageHeader: () => <h1>Audit log</h1> }));
vi.mock("@/components/Toast", () => ({ toast: mocks.toast }));
vi.mock("@/providers/AuthProvider", () => ({
  useRoleAtLeast: (minimum: string) => ["support", "admin", "super_admin"].indexOf(mocks.role) >= ["support", "admin", "super_admin"].indexOf(minimum),
}));
Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
let container: HTMLDivElement | undefined;
let root: Root | undefined;
afterEach(async () => {
  await act(async () => root?.unmount());
  container?.remove();
  container = undefined;
  root = undefined;
  vi.clearAllMocks();
});

it("announces a load failure without claiming pruning is paused, hides request details and retries", async () => {
  mocks.api.auditRetention.mockRejectedValueOnce(new Error("PHI_SENTINEL request failure"));
  container = document.createElement("div");
  document.body.append(container);
  root = createRoot(container);
  await act(async () => root!.render(<AuditPage />));

  const alert = container.querySelector('[role="alert"]');
  expect(alert?.textContent).toBe("Couldn't load the retention policy.");
  expect(container.textContent).not.toContain("Pruning is paused");
  expect(container.textContent).not.toContain("PHI_SENTINEL");
  expect(container.querySelector("select")).not.toBeNull();
  const retry = Array.from(container.querySelectorAll("button")).find((b) => b.textContent === "Retry");
  expect(retry).toBeDefined();
  mocks.api.auditRetention.mockResolvedValueOnce({
    routine_days: 90, days: 365, security_days: 730, exempt_security: false,
  });
  await act(async () => retry!.click());

  expect(mocks.api.auditRetention).toHaveBeenCalledTimes(2);
  expect(container.querySelector('[role="alert"]')).toBeNull();
  expect(container.textContent).toContain("Routine actions90 days");
  expect(container.textContent).toContain("Standard actions365 days");
  expect(mocks.api.setAuditRetention).not.toHaveBeenCalled();
  expect(mocks.api.pruneAuditNow).not.toHaveBeenCalled();
});

it.each(["support", "admin"])("shows effective read-only retention for %s", async (role) => {
  mocks.role = role;
  for (const policy of [
    { routine_days: 90, days: 365, security_days: 730, exempt_security: false },
    { routine_days: 100, days: 500, security_days: 900, exempt_security: false },
    { routine_days: 0, days: 0, security_days: 0, exempt_security: false },
    { routine_days: 90, days: 365, security_days: null, exempt_security: false },
    { routine_days: 90, days: 365, security_days: 730, exempt_security: true },
  ]) {
    mocks.api.auditRetention.mockResolvedValue(policy);
    container = document.createElement("div");
    document.body.append(container);
    root = createRoot(container);
    await act(async () => root!.render(<AuditPage />));
    const card = Array.from(container.querySelectorAll("h3")).find((h) => h.textContent === "Retention")!.parentElement!;
    expect(card.textContent).toContain("Retention changes and manual pruning require a super admin");
    for (const days of [policy.routine_days, policy.days, policy.security_days ?? 730]) {
      expect(card.textContent).toContain(days === 0 ? "Keep indefinitely" : `${days} days`);
    }
    expect(card.textContent).toContain(policy.exempt_security ? "Security exemption: On" : "Security exemption: Off");
    expect(card.querySelectorAll("input, button")).toHaveLength(0);
    expect(container.querySelector("select")).not.toBeNull();
    expect(Array.from(container.querySelectorAll("button")).some((b) => ["Save", "Prune now"].includes(b.textContent ?? ""))).toBe(false);
    expect(mocks.api.setAuditRetention).not.toHaveBeenCalled();
    expect(mocks.api.pruneAuditNow).not.toHaveBeenCalled();
    expect(toast).not.toHaveBeenCalled();
    await act(async () => root!.unmount());
    container.remove();
    root = undefined;
    container = undefined;
  }
});

it.each(["support", "admin", "super_admin"])("renders safe operational rows with absent actors for %s", async (role) => {
  mocks.role = role;
  mocks.api.auditRetention.mockResolvedValue({ routine_days: 90, days: 365, security_days: 730, exempt_security: false });
  mocks.api.listAudit.mockResolvedValue([
    { id: "fixed", created_at: "2026-10-18T12:00:00Z", action: "record_update", actor_type: "user", actor_label: "Patient account", resource: null, reason: "Action recorded." },
    { id: "legacy", created_at: "2026-10-18T12:00:00Z", action: "document_create", actor_type: "user", actor_label: "Patient account", resource: null, reason: "Legacy audit detail removed." },
    { id: "missing", created_at: "2026-10-18T12:00:00Z", action: "key_unwrap", actor_type: "worker", actor_label: "Worker", resource: "30000000-0000-0000-0000-000000000003", reason: "2 key unwraps" },
    { id: "deleted", created_at: "2026-10-18T12:00:00Z", action: "record_read", actor_type: "user", actor_label: null, resource: null, reason: "Legacy audit detail removed." },
  ]);
  container = document.createElement("div");
  document.body.append(container);
  root = createRoot(container);
  await act(async () => root!.render(<AuditPage />));
  expect(container.textContent).toContain("Patient account");
  expect(container.textContent).toContain("Worker");
  expect(container.textContent).toContain("record_update");
  expect(container.textContent).toContain("document_create");
  expect(container.textContent).not.toContain("null");
  expect(container.textContent).not.toContain("undefined");
  expect(container.textContent).not.toContain("PATIENT_PHI_SENTINEL");
  expect(container.querySelectorAll("span.truncate")).toHaveLength(1);
  expect(Array.from(container.querySelectorAll("button")).some((b) => ["Save retention", "Prune now"].includes(b.textContent ?? ""))).toBe(role === "super_admin");
  expect(mocks.api.setAuditRetention).not.toHaveBeenCalled();
  expect(mocks.api.pruneAuditNow).not.toHaveBeenCalled();
});


it("lets only a super admin change retention, each action behind its own fresh step-up", async () => {
  mocks.role = "super_admin";
  mocks.api.auditRetention.mockResolvedValue({ routine_days: 90, days: 365, security_days: 730, exempt_security: false });
  mocks.api.setAuditRetention.mockResolvedValue({ routine_days: 90, days: 365, security_days: 730, exempt_security: false });
  mocks.api.pruneAuditNow.mockResolvedValue({ deleted: 3 });
  container = document.createElement("div");
  document.body.append(container);
  root = createRoot(container);
  await act(async () => root!.render(<AuditPage />));
  expect(container.textContent).toContain("A deployment may set minimum windows: routine 90 days, standard 365 days, security 730 days.");
  const button = (name: string) =>
    Array.from(container!.querySelectorAll("button")).find((b) => b.textContent === name)!;
  // Cancelled confirmation: nothing is sent.
  mocks.stepUp.mockResolvedValueOnce(undefined);
  await act(async () => button("Save retention").click());
  expect(mocks.api.setAuditRetention).not.toHaveBeenCalled();
  mocks.stepUp.mockImplementation((_p: string, _t: string, _a: string, mutate: (r: string) => Promise<unknown>) => mutate("receipt-9"));
  await act(async () => button("Save retention").click());
  expect(mocks.stepUp).toHaveBeenLastCalledWith("retention_change", "instance", "change audit retention", expect.any(Function));
  expect(mocks.api.setAuditRetention).toHaveBeenCalledWith(
    { routine_days: 90, days: 365, security_days: 730, exempt_security: false },
    "receipt-9",
  );
  vi.stubGlobal("confirm", () => true);
  await act(async () => button("Prune now").click());
  expect(mocks.stepUp).toHaveBeenLastCalledWith("audit_prune", "instance", "prune the audit log", expect.any(Function));
  expect(mocks.api.pruneAuditNow).toHaveBeenCalledWith("receipt-9");
  vi.unstubAllGlobals();
});
