import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it } from "vitest";
import { demoMe, demoMembers, demoUnit } from "../../.storybook/withApp";
import { AuthContext } from "@/providers/AuthProvider";
import { UnitContext } from "@/providers/UnitProvider";
import { StandTestPanel } from "./StandTestPanel";
import { TriggersPanel } from "./TriggersPanel";

afterEach(cleanup);

it("keeps rich-panel logging and reminders read-only for a viewer", () => {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
  const member = demoMembers[0];
  qc.setQueryData(["condition-pack-catalog", "fam_demo"], { packs: [{ key: "migraine", symptom_kinds: ["migraine"], checkin_fields: [], disclaimer: "An association." }] });
  qc.setQueryData(["trigger-analysis", "fam_demo", member.id, "migraine"], { status: "locked", attacks_logged: 3, attacks_needed: 8, findings: [] });
  qc.setQueryData(["events", "fam_demo", member.id, "checkin"], []);
  qc.setQueryData(["orthostatic-summary", "fam_demo", member.id], { count: 1, threshold: 30, trend: [] });
  const unit = { ...demoUnit, role: "viewer" as const };
  render(<QueryClientProvider client={qc}><MemoryRouter>
    <AuthContext.Provider value={{ user: demoMe, loading: false, sessionUnverified: false, login: async () => null, completeTwofa: async () => {}, loginWithPasskey: async () => {}, logout: () => {}, refreshUser: async () => {} }}>
      <UnitContext.Provider value={{ units: [unit], activeUnit: unit, setActiveUnitId: () => {} }}>
        <TriggersPanel familyId="fam_demo" member={member} packKey="migraine" recordId="rec_condition" />
        <StandTestPanel familyId="fam_demo" member={member} />
      </UnitContext.Provider>
    </AuthContext.Provider>
  </MemoryRouter></QueryClientProvider>);
  expect(screen.getByText("Pattern-finding unlocks at 8 attacks")).toBeTruthy();
  expect(screen.queryAllByRole("button", { name: /Log migraine|Check in|Log a test/ })).toHaveLength(0);
  expect(screen.queryByRole("switch")).toBeNull();
});
