import { act } from "react";
import { createRoot } from "react-dom/client";
import { expect, it, vi } from "vitest";
import { DataSourcesPage } from "@/pages/DataSourcesPage";

// The Data sources page without an extension: the stub's `dataSourceSections` is empty, so the
// hosted demo card and its heading are absent and nothing calls /admin/demo.

vi.mock("#extension/admin", async () => await import("./index"));
vi.mock("@/providers/AuthProvider", () => ({ useRoleAtLeast: () => true }));
vi.mock("@/components/Toast", () => ({ toast: vi.fn() }));
vi.mock("@/components/OperatorStepUp", () => ({ useStepUp: () => vi.fn() }));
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
  },
}));

it("shows no demo section", async () => {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await act(async () => root.render(<DataSourcesPage />));
  const headings = Array.from(container.querySelectorAll("h2")).map((h) => h.textContent);
  expect(headings).toContain("AI assistant");
  expect(headings).not.toContain("Demo mode");
  await act(async () => root.unmount());
  container.remove();
});
