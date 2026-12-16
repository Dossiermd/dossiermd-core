import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import { api } from "@/lib/api";
import type { IntegrationAdmin } from "@/lib/types";
import { useLoad } from "@/lib/useLoad";
import { IntegrationsPage } from "./IntegrationsPage";
import { summarizeTargeting } from "@/components/TargetsEditor";

vi.mock("@/lib/useLoad", () => ({ useLoad: vi.fn() }));
const role = vi.hoisted(() => ({ admin: false }));
vi.mock("@/providers/AuthProvider", () => ({ useRoleAtLeast: () => role.admin }));
const stepUp = vi.hoisted(() =>
  vi.fn((_purpose: string, _target: string, _action: string, mutate: (r: string) => Promise<unknown>) =>
    mutate("receipt-1"),
  ),
);
vi.mock("@/components/OperatorStepUp", () => ({ useStepUp: () => stepUp }));

function renderIntegration(beta: boolean, over: Partial<IntegrationAdmin> = {}) {
  const switchedOff = over.switched_off ?? false;
  const integration: IntegrationAdmin = {
    key: switchedOff ? "strava" : "polar",
    label: switchedOff ? "Strava" : "Polar",
    category: "wearable",
    description: "Heart rate, HRV, SpO₂ and temperature readings — cloud sync via OAuth.",
    platforms: ["web", "android", "ios"],
    provider: switchedOff ? "strava" : "polar",
    beta,
    available: !switchedOff,
    switched_off: switchedOff,
    configured: false,
    flag_key: switchedOff ? "integration_strava" : "integration_polar",
    default_enabled: switchedOff,
    rules: {},
    ...over,
  };
  vi.mocked(useLoad).mockReturnValue({
    data: [integration],
    loading: false,
    error: null,
    reload: vi.fn(),
  });
  return renderToStaticMarkup(<IntegrationsPage />);
}

describe("IntegrationsPage validation badge", () => {
  it("explains that off pauses existing work without disabling cleanup", () => {
    expect(renderIntegration(false)).toContain("Turning this off pauses new and existing work. Removing connections and downloading data stay available.");
  });
  it("renders Beta with the generic muted tone even when not offered or configured", () => {
    const html = renderIntegration(true);
    const badges = html.match(/<span[^>]*>Beta<\/span>/g);

    expect(badges).toHaveLength(1);
    expect(badges?.[0]).toContain("bg-muted text-muted-foreground");
    expect(badges?.[0]).not.toContain("text-amber-600");
    expect(html).toContain("Needs server config");
  });

  it("does not render Beta for a validated integration", () => {
    expect(renderIntegration(false)).not.toContain(">Beta</span>");
  });

  it("renders the targeting summary for a connector that is not switched off", () => {
    const html = renderIntegration(false, { default_enabled: true });
    expect(html).toContain(`>${summarizeTargeting({}, true)}</span>`);
  });

  it("labels a switched-off connector and disables its default toggle", () => {
    const html = renderIntegration(true, { switched_off: true });
    expect(html).toContain(">Switched off</span>");
    expect(html).toContain("This connector is switched off in code and cannot be enabled here.");
    expect(html).not.toContain("Planned — no connector yet");
    expect(html).not.toContain(">Beta</span>");
    expect(html).not.toContain(`>${summarizeTargeting({}, true)}</span>`);
    expect(html.match(/<button[^>]*role="switch"[^>]*>/)?.[0]).toContain("disabled");
    expect(html.match(/<button[^>]*role="switch"[^>]*>/)?.[0]).toContain('aria-checked="false"');
  });
});


it.each(["libreview", "health_connect", "future_phone"])("shows credential-free phone integration %s without a server configuration warning", (key) => {
  const html = renderIntegration(false, {
    key, label: "Phone integration", provider: null,
    platforms: ["android", "ios"], configured: true, default_enabled: true,
  });
  expect(html).toContain("Available on phone");
  expect(html).not.toContain("Needs server config");
  expect(html).not.toContain(">Web<");
});


it("derives the phone badge from the registry even when configured is false", () => {
  expect(renderIntegration(false, {
    key: "future_phone", provider: null, platforms: ["android"], configured: false,
  })).toContain("Available on phone");
});

it.each([
  { provider: "polar", platforms: ["android"] },
  { provider: null, platforms: ["web", "android"] },
  { provider: null, platforms: ["android"], available: false },
])("does not offer a phone badge for $provider on $platforms", (over) => {
  expect(renderIntegration(false, { configured: true, ...over })).not.toContain("Available on phone");
});

it("hides phone and targeting badges even if a switched-off registry row claims availability", () => {
  const html = renderIntegration(true, { switched_off: true, available: true, provider: null, platforms: ["android"] });
  expect(html).toContain(">Switched off</span>");
  expect(html).not.toContain("Available on phone");
  expect(html).not.toContain(">Beta</span>");
  expect(html).not.toContain(`>${summarizeTargeting({}, true)}</span>`);
});

it("asks for a fresh passkey confirmation before switching a connector for everyone", async () => {
  role.admin = true;
  renderIntegration(false);
  const update = vi.spyOn(api, "updateIntegration").mockResolvedValue({} as IntegrationAdmin);
  render(<IntegrationsPage />);
  fireEvent.click(screen.getByRole("switch"));
  await waitFor(() =>
    expect(update).toHaveBeenCalledWith("polar", { default_enabled: true }, "receipt-1"),
  );
  expect(stepUp).toHaveBeenCalledWith(
    "destructive", "instance", "change who gets this integration", expect.any(Function),
  );
  cleanup();
  role.admin = false;
});

it("keeps the default switch read-only for a role below admin", () => {
  role.admin = false;
  renderIntegration(false);
  const update = vi.spyOn(api, "updateIntegration");
  render(<IntegrationsPage />);
  const toggle = screen.getByRole("switch") as HTMLButtonElement;
  expect(toggle.disabled).toBe(true);
  fireEvent.click(toggle);
  expect(update).not.toHaveBeenCalled();
  cleanup();
});
