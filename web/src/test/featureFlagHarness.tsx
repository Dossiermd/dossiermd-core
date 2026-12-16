import { act, cleanup, render } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import type { ReactNode } from "react";
import { vi } from "vitest";
import { FeatureFlagProvider } from "@/lib/featureFlags";
import { AuthContext } from "@/providers/AuthProvider";
import { UnitContext } from "@/providers/UnitProvider";
import { ActiveMemberProvider } from "@/providers/ActiveMemberProvider";
import { LeaveFamilyResultProvider } from "@/providers/LeaveFamilyResultProvider";
import type { Me, Member, Unit } from "@/lib/types";

export function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (error: unknown) => void;
  const promise = new Promise<T>((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}

export const memberFixture: Member = {
  id: "member-a", display_name: "Test Person", relationship_label: null,
  sex: null, birth_year: null, birth_date: null, is_deceased: false, deceased_on: null,
  deceased_on_approximate: false, blood_type: null, is_self: true, user_id: "user-a",
  has_photo: false, linked_unit_name: null,
};

type Scope = { familyId?: string; userId?: string | null; hidden?: string[]; demo?: boolean; role?: Unit["role"] };
const clients: QueryClient[] = [];
export function cleanupFlagHarness() {
  cleanup();
  for (const client of clients.splice(0)) { void client.cancelQueries(); client.clear(); }
  vi.restoreAllMocks();
  vi.useRealTimers();
}

export function renderFlagHarness(children: ReactNode, options: Scope & {
  path?: string; route?: string; domains?: boolean; strict?: boolean; seed?: (client: QueryClient) => void;
} = {}) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity } } });
  clients.push(client);
  options.seed?.(client);
  let scope: Scope = { familyId: "family-a", userId: "user-a", hidden: [], ...options };
  let location = "";
  function Location() { const loc = useLocation(); location = loc.pathname + loc.search + loc.hash; return null; }
  const setFeatureVisibility = vi.fn(async () => true);
  function tree() {
    const unit: Unit = { id: scope.familyId!, name: "Test family", is_personal: true, role: scope.role ?? "owner" };
    const user: Me | null = scope.userId ? {
      id: scope.userId, email: "flags@example.test", email_status: "verified", pending_email: null,
      display_name: "Test Person", is_superuser: false, is_demo: scope.demo ?? false,
      country: "GB", timezone: "Europe/London", temperature_unit: null, unit_system: null,
      hidden_features: scope.hidden ?? [], favorite_hubs: [],
      disclaimer_acknowledged_at: "2026-10-20T00:00:00Z", onboarding: {}, units: [unit],
    } : null;
    return <QueryClientProvider client={client}>
      <AuthContext.Provider value={{ user, loading: false, sessionUnverified: false,
        login: vi.fn(), completeTwofa: vi.fn(), loginWithPasskey: vi.fn(), logout: vi.fn(),
        refreshUser: vi.fn(), setFeatureVisibility }}>
        <UnitContext.Provider value={{ units: user ? [unit] : [], activeUnit: user ? unit : null, setActiveUnitId: vi.fn() }}>
          <FeatureFlagProvider><MemoryRouter initialEntries={[options.path ?? "/inbox"]}>
            <Location /><Routes><Route path="/" element={<p>Home</p>} /><Route path={options.route ?? "*"} element={options.domains
              ? <ActiveMemberProvider><LeaveFamilyResultProvider>{children}</LeaveFamilyResultProvider></ActiveMemberProvider>
              : children} /></Routes>
          </MemoryRouter></FeatureFlagProvider>
        </UnitContext.Provider>
      </AuthContext.Provider>
    </QueryClientProvider>;
  }
  const view = render(tree(), {reactStrictMode: options.strict ?? false});
  return { client, location: () => location, setFeatureVisibility,
    rerenderScope(next: Scope) { scope = { ...scope, ...next }; act(() => view.rerender(tree())); },
    rerenderChildren(next: ReactNode) { children = next; act(() => view.rerender(tree())); },
    unmount: view.unmount,
  };
}
