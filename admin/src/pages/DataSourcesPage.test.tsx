import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api, ApiError } from "@/lib/api";
import { DataSourcesPage } from "./DataSourcesPage";

let role = "admin";
vi.mock("@/providers/AuthProvider", () => ({
  useRoleAtLeast: (minimum: string) => minimum === "admin" || role === "super_admin",
}));
vi.mock("@/components/Toast", () => ({ toast: vi.fn() }));
const stepUp = vi.hoisted(() =>
  vi.fn((_purpose: string, _target: string, _action: string, mutate: (r: string) => Promise<unknown>) =>
    mutate("receipt-1"),
  ),
);
vi.mock("@/components/OperatorStepUp", () => ({ useStepUp: () => stepUp }));
vi.mock("@/lib/api", async (original) => ({
  ...(await original<typeof import("@/lib/api")>()),
  api: {
    foodSources: vi.fn().mockResolvedValue([]),
    codeSources: vi.fn().mockResolvedValue([]),
    supplementSources: vi.fn().mockResolvedValue([]),
    aiSettings: vi.fn().mockResolvedValue({
      provider: "openai", base_url: "http://private.test/v1", model: "local",
      configured: true, reachable: true, embed_model: "local-embed",
    }),
    setAiSettings: vi.fn(),
  },
}));

let container: HTMLDivElement;
let root: ReturnType<typeof createRoot>;

beforeEach(() => {
  role = "admin";
  vi.clearAllMocks();
  container = document.createElement("div");
  document.body.append(container);
  root = createRoot(container);
});
afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
});

async function render() {
  await act(async () => root.render(<DataSourcesPage />));
}

describe("AI settings permission and validation", () => {
  it("keeps AI status visible and disables edits for an admin operator", async () => {
    await render();
    expect(container.textContent).toContain("service online");
    expect(container.textContent).toContain("Only a super admin can change where patient data is sent.");
    expect(container.querySelector("select")?.disabled).toBe(true);
    const inputs = Array.from(container.querySelectorAll("input"));
    expect(inputs.map((input) => input.value)).toEqual(["http://private.test/v1", "local"]);
    expect(inputs.every((input) => input.disabled)).toBe(true);
    const save = Array.from(container.querySelectorAll("button")).find((button) => button.textContent === "Save");
    expect(save?.disabled).toBe(true);
    expect(api.setAiSettings).not.toHaveBeenCalled();
  });

  it("shows the server's plain 422 message to a super admin", async () => {
    role = "super_admin";
    vi.mocked(api.setAiSettings).mockRejectedValueOnce(
      new ApiError(422, "Enable external AI before saving an external AI provider URL."),
    );
    await render();
    const save = Array.from(container.querySelectorAll("button")).find((button) => button.textContent === "Save");
    expect(save?.disabled).toBe(false);
    await act(async () => save?.click());
    expect(container.querySelector('[role="alert"]')?.textContent).toBe(
      "Enable external AI before saving an external AI provider URL.",
    );
  });

  it("clears the hidden forwarding URL when saving the extractive provider", async () => {
    role = "super_admin";
    const saved = {
      provider: "openai", base_url: "https://external.test/v1", model: "local",
      configured: true, reachable: true, embed_model: "local-embed",
    };
    vi.mocked(api.aiSettings).mockResolvedValueOnce(saved);
    vi.mocked(api.setAiSettings).mockResolvedValueOnce({ ...saved, provider: "extractive", base_url: "" });
    await render();
    const provider = container.querySelector("select")!;
    await act(async () => {
      provider.value = "extractive";
      provider.dispatchEvent(new Event("change", { bubbles: true }));
    });
    expect(container.querySelector("input")).toBeNull();
    const save = Array.from(container.querySelectorAll("button")).find((button) => button.textContent === "Save");
    await act(async () => save?.click());
    expect(stepUp).toHaveBeenCalledWith("destructive", "instance", expect.any(String), expect.any(Function));
    expect(api.setAiSettings).toHaveBeenCalledWith({ provider: "extractive", base_url: "", model: "local" }, "receipt-1");
  });
});
