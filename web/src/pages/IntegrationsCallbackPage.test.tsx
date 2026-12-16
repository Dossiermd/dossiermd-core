import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { toast } from "sonner";
import { api } from "@/lib/api";
import { saveResume } from "@/lib/onboardingResume";
import { IntegrationsCallbackPage } from "./IntegrationsCallbackPage";

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api")>();
  return {
    ...actual,
    api: { ...actual.api, completeOauth: vi.fn() },
  };
});

vi.mock("@/providers/AuthProvider", async (original) => ({
  ...(await original<typeof import("@/providers/AuthProvider")>()),
  useAuth: () => ({ user: { id: "u1" } }),
}));

afterEach(() => {
  vi.clearAllMocks();
  sessionStorage.clear();
});

describe("OAuth integration callback", () => {
  it("reports the completed direct Polar pull", async () => {
    vi.mocked(api.completeOauth).mockResolvedValue({
      id: "integration-1",
      provider: "polar",
      beta: true,
      member_id: "member-1",
      member_name: "Jane",
      status: "active",
      region: null,
      last_synced_at: "2026-09-10T08:30:00Z",
      last_error: null,
      reading_count: 37,
    });
    sessionStorage.setItem(
      "dm_oauth",
      JSON.stringify({ familyId: "family-1", provider: "polar", memberId: "member-1" }),
    );
    const client = new QueryClient();

    render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={["/integrations/callback?code=code&state=state"]}>
          <IntegrationsCallbackPage />
        </MemoryRouter>
      </QueryClientProvider>,
    );

    await waitFor(() =>
      expect(toast.success).toHaveBeenCalledWith("Connected — pulled 37 reading(s)."),
    );
    expect(api.completeOauth).toHaveBeenCalledTimes(1);
  });

  const connected = {
    id: "integration-1", provider: "withings", beta: false, member_id: "member-1", member_name: "Jane",
    status: "active", region: null, last_synced_at: null, last_error: null, reading_count: 1,
  };
  async function finishConnect(marker?: { userId: string; step: string }) {
    vi.mocked(api.completeOauth).mockResolvedValue(connected as never);
    sessionStorage.setItem(
      "dm_oauth",
      JSON.stringify({ familyId: "family-1", provider: "withings", memberId: "member-1" }),
    );
    if (marker) saveResume({ ...marker, saved: [] });
    const { findByText } = render(
      <QueryClientProvider client={new QueryClient()}>
        <MemoryRouter initialEntries={["/integrations/callback?code=code&state=state"]}>
          <Routes>
            <Route path="/integrations/callback" element={<IntegrationsCallbackPage />} />
            <Route path="/integrations" element={<p>integrations page</p>} />
            <Route path="/" element={<p>home page</p>} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );
    return findByText;
  }

  it("goes back to Home (and keeps the marker) when the connect started from the setup wizard", async () => {
    const findByText = await finishConnect({ userId: "u1", step: "device" });
    await findByText("home page");
    expect(sessionStorage.getItem("dm_onboarding_resume")).not.toBeNull();
  });

  it("goes to Integrations without a marker", async () => {
    const findByText = await finishConnect();
    await findByText("integrations page");
  });

  it("ignores another user's marker", async () => {
    const findByText = await finishConnect({ userId: "someone-else", step: "device" });
    await findByText("integrations page");
  });
});
