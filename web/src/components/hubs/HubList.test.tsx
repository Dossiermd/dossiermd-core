import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it } from "vitest";
import { demoFeatureFlags, demoMe, demoUnit } from "../../../.storybook/withApp";
import { sessionEpoch } from "@/lib/api";
import { FeatureFlagProvider } from "@/lib/featureFlags";
import { AuthContext } from "@/providers/AuthProvider";
import { UnitContext } from "@/providers/UnitProvider";
import { HubList } from "./HubList";

afterEach(cleanup);

// A real-shaped virtual id (the legacy-star rule parses `r:<uuid>:<n>`).
const REC = "0a0b0101-0000-4000-8000-000000000101";
const VIRTUAL = `r:${REC}:0`;

const row = (over: Record<string, unknown>) => ({
  member_id: "mem_self",
  record_id: null,
  is_virtual: false,
  customized: false,
  hidden: false,
  tile_count: 3,
  position: 0,
  ...over,
});

function mount(favorite_hubs: string[] = []) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity, gcTime: Infinity } } });
  // The real flag provider, with the policy already resolved.
  qc.setQueryData(["feature-flags", demoMe.id, sessionEpoch(), demoUnit.id], demoFeatureFlags);
  qc.setQueryData(["hubs", "fam_demo", "list", "mem_self"], [
    row({ id: VIRTUAL, title: "Diabetes", is_virtual: true, record_id: REC, position: 1 }),
    row({ id: "h1", title: "Marathon prep", customized: true, position: 0 }),
    row({ id: "h2", title: "Old hub", hidden: true, position: 2 }),
  ]);
  render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <AuthContext.Provider
          value={{
            user: { ...demoMe, favorite_hubs },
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
            <FeatureFlagProvider><HubList familyId="fam_demo" memberId="mem_self" memberName="Jane" /></FeatureFlagProvider>
          </UnitContext.Provider>
        </AuthContext.Provider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("HubList", () => {
  it("lists visible hubs in their saved order, linking by encoded id", () => {
    mount();
    const links = screen.getAllByRole("link");
    expect(links.map((l) => l.textContent?.split(/\d/)[0].trim())).toEqual(["Marathon prep", "Diabetes"]);
    expect(links[1].getAttribute("href")).toBe(`/hubs/r%3A${REC}%3A0`);
    expect(screen.queryByText("Old hub")).toBeNull();
  });

  it("reveals hidden hubs on request", () => {
    mount();
    fireEvent.click(screen.getByRole("button", { name: /Show hidden hubs/ }));
    expect(screen.getByText("Old hub")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Show this hub" })).toBeTruthy();
  });

  it("shows a pre-hubs record star on that record's first hub", () => {
    mount([REC]);
    expect(screen.getAllByRole("button", { name: "Remove from shortcuts" })).toHaveLength(1);
  });
});
