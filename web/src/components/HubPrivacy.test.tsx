// The hub share dialog: the share-preview drop list and the private-condition block come from
// GET …/share-preview (a read → fetch spy); minting is a mutation (→ the harness's mutation log).
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { fetchUrl } from "@/test/fetchUrl";
import { FeatureFlagProvider } from "@/lib/featureFlags";
import { demoMe, demoMembers, demoUnit } from "../../.storybook/withApp";
import type { HubTile } from "@/lib/hubTypes";
import { AuthContext } from "@/providers/AuthProvider";
import { UnitContext } from "@/providers/UnitProvider";
import { Button } from "@/components/ui/button";
import { ReportShareDialog } from "./ReportShareDialog";
import { reachReportDelivery, stubReportPreview } from "@/test/reportReviewHarness";
import { REPORT_REVIEW_COPY } from "@/lib/reportReview";


vi.mock("@/lib/api", async (importOriginal) => importOriginal<typeof import("@/lib/api")>());

function json(body: unknown) {
  return { ok: true, status: 200, statusText: "OK", json: async () => body } as unknown as Response;
}

const tiles = [
  { id: "t1", kind: "note", width: "half", height: "short", title: "Plan", window: null, text: "x" },
  { id: "t2", kind: "mood", width: "half", height: "short", title: null, window: null },
] as unknown as HubTile[];

function mount(preview: unknown, status = 409, code = "private_source", message = "Refused") {
  stubReportPreview();
  const fetch = vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const path = fetchUrl(input).pathname;
    if (path.endsWith("/feature-flags")) return json({ documents: true, labs: true });
    if (path.endsWith("/share-preview")) return json(preview);
    if (path.endsWith("/report-links")) {
      if (init?.method === "POST") return new Response(JSON.stringify({ detail: { code, message } }), { status, headers: { "Content-Type": "application/json" } });
      return json([]);
    }
    return new Promise<Response>(() => {});
  });
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity } } });
  render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <AuthContext.Provider
          value={{
            user: demoMe,
            loading: false,
            sessionUnverified: false,
            login: async () => null,
            completeTwofa: async () => {},
            loginWithPasskey: async () => {},
            logout: () => {},
            refreshUser: async () => {},
          }}
        >
          <UnitContext.Provider value={{ units: [demoUnit], activeUnit: demoUnit, setActiveUnitId: () => {} }}>
            <FeatureFlagProvider><ReportShareDialog
              familyId="fam_demo"
              member={demoMembers[0]}
              hub={{
                id: "h1",
                title: "Diabetes",
                tiles,
                window: { preset: "30d", start: null, end: null },
                savedWindow: { preset: "90d", start: null, end: null },
              }}
              trigger={<Button>Share</Button>}
            /></FeatureFlagProvider>
          </UnitContext.Provider>
        </AuthContext.Provider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: "Share" }));
  return fetch;
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("hub privacy refusals", () => {
  it.each([[404, "This report is unavailable."], [422, "Check the expiry"]] as const)("keeps %s separate from a privacy refusal", async (status, expected) => {
    mount({ blocked: false, included: ["t1"], tiles: [], dropped: [] }, status, "invalid", "Check the expiry");
    await reachReportDelivery();
    const button = await screen.findByRole("button", { name: /Create protected link|Send protected link/ });
    await waitFor(() => expect((button as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(button);
    expect(await screen.findByText(expected)).toBeTruthy();
    expect(screen.queryByText("Copy link")).toBeNull();
  });
  it.each(["private_source", "hub_private_condition"])("retains the draft and disables sharing after late %s", async (code) => {
    const fetch = mount({ blocked: false, included: ["t1"], tiles: [], dropped: [] }, 409, code);
    await reachReportDelivery();
    const button = await screen.findByRole("button", { name: /Create protected link|Send protected link/ });
    await waitFor(() => expect((button as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(button);
    expect(await screen.findByText("This hub contains information from a private condition and cannot be shared.")).toBeTruthy();
    // The receipt is dropped and the hub can no longer be reviewed for sharing.
    expect((screen.getByRole("button", { name: REPORT_REVIEW_COPY.REVIEW_ACTION }) as HTMLButtonElement).disabled).toBe(true);
    expect(fetch.mock.calls.filter(([, init]) => init?.method === "POST")).toHaveLength(1);
    expect(screen.queryByText("Copy link")).toBeNull();
  });
  it("does not classify another conflict as private", async () => {
    mount({ blocked: false, included: ["t1"], tiles: [], dropped: [] }, 409, "other_conflict", "Changed; try again");
    await reachReportDelivery();
    const button = await screen.findByRole("button", { name: /Create protected link|Send protected link/ });
    await waitFor(() => expect((button as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(button);
    expect(await screen.findByText("Changed; try again")).toBeTruthy();
    expect(screen.queryByText("This hub contains information from a private condition and cannot be shared.")).toBeNull();
  });
});
