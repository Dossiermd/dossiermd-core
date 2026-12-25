import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { toast } from "sonner";
import { api } from "@/lib/api";
import { IntegrationsCallbackPage } from "./IntegrationsCallbackPage";

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api")>();
  return {
    ...actual,
    api: { ...actual.api, completeOauth: vi.fn() },
  };
});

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
  async function finishConnect() {
    vi.mocked(api.completeOauth).mockResolvedValue(connected as never);
    sessionStorage.setItem(
      "dm_oauth",
      JSON.stringify({ familyId: "family-1", provider: "withings", memberId: "member-1" }),
    );
    const { findByText } = render(
      <QueryClientProvider client={new QueryClient()}>
        <MemoryRouter initialEntries={["/integrations/callback?code=code&state=state"]}>
          <Routes>
            <Route path="/integrations/callback" element={<IntegrationsCallbackPage />} />
            <Route path="/integrations" element={<p>integrations page</p>} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );
    return findByText;
  }

  it("goes to Integrations when connected", async () => {
    const findByText = await finishConnect();
    await findByText("integrations page");
  });
});
