import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api";
import { RESUME_KEY, takeResume } from "@/lib/onboardingResume";
import type { RecapItem } from "@/lib/onboardingRecap";
import type { Member } from "@/lib/types";
import { DeviceStep } from "./DeviceStep";
import { StarterRecapContext, StarterSavedContext } from "./contexts";

const api = vi.hoisted(() => ({ oauthAuthorize: vi.fn(), listIntegrations: vi.fn() }));
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  api,
}));
const flags = vi.hoisted(() => ({ on: new Set<string>() }));
vi.mock("@/lib/featureFlags", async (original) => ({
  ...(await original<typeof import("@/lib/featureFlags")>()),
  useFeatureFlags: () => (key: string) => flags.on.has(key),
}));
vi.mock("@/providers/AuthProvider", async (original) => ({
  ...(await original<typeof import("@/providers/AuthProvider")>()),
  useAuth: () => ({ user: { id: "u1" } }),
}));

const self = { id: "self-1", display_name: "Jamie", is_self: true } as Member;
const SAVED: RecapItem[] = [{ kind: "record", id: "r1", label: "Asthma", href: "/records" }];

const assign = vi.fn();
function setup(opts: { connected?: unknown[] } = {}) {
  api.listIntegrations.mockResolvedValue(opts.connected ?? []);
  const onDone = vi.fn();
  const recap: RecapItem[] = [];
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <StarterSavedContext.Provider value={() => SAVED}>
        <StarterRecapContext.Provider value={(i) => recap.push(i)}>
          <DeviceStep familyId="f1" self={self} onDone={onDone} />
        </StarterRecapContext.Provider>
      </StarterSavedContext.Provider>
    </QueryClientProvider>,
  );
  return { onDone, recap };
}

beforeEach(() => {
  sessionStorage.clear();
  flags.on = new Set(["integration_withings", "integration_oura", "integration_fitbit"]);
  api.oauthAuthorize.mockReset();
  api.oauthAuthorize.mockResolvedValue({ provider: "withings", authorize_url: "https://vendor.example/consent" });
  assign.mockReset();
  Object.defineProperty(window, "location", {
    configurable: true,
    value: { ...window.location, set href(v: string) { assign(v); } },
  });
});
afterEach(cleanup);

describe("DeviceStep", () => {
  it("lists the connectors the operator turned on, never a retired one", async () => {
    setup();
    expect(await screen.findByText("Withings")).toBeTruthy();
    expect(screen.getByText("Oura")).toBeTruthy();
    expect(screen.queryByText("Fitbit")).toBeNull(); // flag on, but its connect is retired
    expect(screen.queryByText("Dexcom")).toBeNull(); // flag off
  });

  it("says plainly when nothing can be connected", async () => {
    flags.on = new Set();
    setup();
    expect(await screen.findByText(/no devices are available to connect yet/i)).toBeTruthy();
  });

  it("saves the resume marker BEFORE it starts the connect, then redirects to the provider", async () => {
    let markerAtAuthorize: ReturnType<typeof takeResume> = null;
    api.oauthAuthorize.mockImplementation(async () => {
      markerAtAuthorize = takeResume("u1");
      return { provider: "withings", authorize_url: "https://vendor.example/consent" };
    });
    setup();
    fireEvent.click(await screen.findByRole("button", { name: /connect withings/i }));
    await waitFor(() => expect(assign).toHaveBeenCalledWith("https://vendor.example/consent"));
    // Only kind, id and href survive the round trip — the label ("Asthma") is rebuilt neutrally.
    expect(markerAtAuthorize).toEqual({
      step: "device",
      saved: [{ kind: "record", id: "r1", label: "Condition", href: "/records" }],
    });
    expect(sessionStorage.getItem(RESUME_KEY)).not.toContain("Asthma");
    expect(api.oauthAuthorize).toHaveBeenCalledWith("f1", "withings", "self-1");
    expect(JSON.parse(sessionStorage.getItem("dm_oauth")!)).toEqual({ familyId: "f1", provider: "withings", memberId: "self-1" });
  });

  it("drops the marker again when the connect cannot start, and says why", async () => {
    api.oauthAuthorize.mockRejectedValue(new ApiError(400, "That provider isn't set up here."));
    setup();
    fireEvent.click(await screen.findByRole("button", { name: /connect withings/i }));
    expect(await screen.findByText("That provider isn't set up here.")).toBeTruthy();
    expect(sessionStorage.getItem(RESUME_KEY)).toBeNull();
    expect(assign).not.toHaveBeenCalled();
  });

  it("after the round trip it shows what is connected and Continue files it in the recap", async () => {
    const { onDone, recap } = setup({
      connected: [{ id: "i1", provider: "withings", member_id: "self-1", status: "active" }],
    });
    expect(await screen.findByText(/connected/i)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /continue/i }));
    expect(recap).toEqual([expect.objectContaining({ kind: "device", id: "i1", label: "Withings connected", href: "/integrations" })]);
    expect(onDone).toHaveBeenCalled();
  });
});
