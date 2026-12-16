import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { api } from "@/lib/api";
import { FeatureFlagsPage } from "./FeatureFlagsPage";

vi.mock("@/components/AdminShell", () => ({
  PageHeader: ({ title, subtitle, action }: { title: string; subtitle: string; action?: React.ReactNode }) => (
    <><h1>{title} {subtitle}</h1>{action}</>
  ),
}));
const role = vi.hoisted(() => ({ admin: true }));
vi.mock("@/providers/AuthProvider", () => ({ useRoleAtLeast: () => role.admin }));
const stepUp = vi.hoisted(() =>
  vi.fn((_purpose: string, _target: string, _action: string, mutate: (r: string) => Promise<unknown>) =>
    mutate("receipt-1"),
  ),
);
vi.mock("@/components/OperatorStepUp", () => ({ useStepUp: () => stepUp }));
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); role.admin = true; });

it("describes restored defaults and preserves the override until an explicit mutation", async () => {
  vi.spyOn(api, "listFlags").mockResolvedValue([{
    id: "flag", key: "treatments", description: "", default_enabled: false,
    rules: { allow: { users: ["user"] } }, updated_by: null, updated_at: "2026-10-20",
  }]);
  const update = vi.spyOn(api, "updateFlag");
  const remove = vi.spyOn(api, "deleteFlag").mockResolvedValue(undefined);
  const confirm = vi.fn(() => true);
  vi.stubGlobal("confirm", confirm);
  render(<FeatureFlagsPage />);
  expect(await screen.findByText("treatments")).toBeTruthy();
  expect(screen.getByText("Turning this off pauses new and existing work. Revocation and data downloads stay available.")).toBeTruthy();
  expect(update).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: /delete/i }));
  await waitFor(() => expect(remove).toHaveBeenCalledWith("flag", "receipt-1"));
  expect(stepUp).toHaveBeenCalledWith("destructive", "flag", "delete this flag", expect.any(Function));
  expect(confirm).toHaveBeenCalledWith(expect.stringContaining("registered default"));
});

const FLAG = {
  id: "flag", key: "treatments", description: "", default_enabled: false,
  rules: { allow: { users: ["user"] } }, updated_by: null, updated_at: "2026-10-20",
};

it("asks for a fresh passkey confirmation before switching a flag for everyone", async () => {
  stepUp.mockClear();
  vi.spyOn(api, "listFlags").mockResolvedValue([FLAG]);
  const update = vi.spyOn(api, "updateFlag").mockResolvedValue(FLAG);
  render(<FeatureFlagsPage />);
  fireEvent.click(await screen.findByRole("switch", { name: "Default for treatments" }));
  await waitFor(() =>
    expect(update).toHaveBeenCalledWith("flag", { default_enabled: true }, "receipt-1"),
  );
  expect(stepUp).toHaveBeenCalledWith("destructive", "flag", "change who gets this flag", expect.any(Function));
});

it("keeps the default switch read-only for a role below admin", async () => {
  role.admin = false;
  vi.spyOn(api, "listFlags").mockResolvedValue([FLAG]);
  const update = vi.spyOn(api, "updateFlag");
  render(<FeatureFlagsPage />);
  const toggle = (await screen.findByRole("switch", { name: "Default for treatments" })) as HTMLButtonElement;
  expect(toggle.disabled).toBe(true);
  fireEvent.click(toggle);
  expect(update).not.toHaveBeenCalled();
});

it("saves a description-only edit without a confirmation and sends no targeting", async () => {
  stepUp.mockClear();
  vi.spyOn(api, "listFlags").mockResolvedValue([FLAG]);
  const update = vi.spyOn(api, "updateFlag").mockResolvedValue(FLAG);
  render(<FeatureFlagsPage />);
  fireEvent.click(await screen.findByRole("button", { name: "Edit treatments" }));
  fireEvent.change(screen.getByLabelText("Description"), { target: { value: "Cycles" } });
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  await waitFor(() => expect(update).toHaveBeenCalledWith("flag", { description: "Cycles" }));
  expect(stepUp).not.toHaveBeenCalled();
});

it("creates a flag only behind a fresh passkey confirmation", async () => {
  stepUp.mockClear();
  vi.spyOn(api, "listFlags").mockResolvedValue([]);
  const create = vi.spyOn(api, "createFlag").mockResolvedValue(FLAG);
  render(<FeatureFlagsPage />);
  fireEvent.click(await screen.findByRole("button", { name: /new flag/i }));
  fireEvent.change(screen.getByPlaceholderText("exercise"), { target: { value: "beta_thing" } });
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  await waitFor(() =>
    expect(create).toHaveBeenCalledWith(
      expect.objectContaining({ key: "beta_thing", default_enabled: false }), "receipt-1",
    ),
  );
  expect(stepUp).toHaveBeenCalledWith("destructive", "instance", "create this flag", expect.any(Function));
});
