import { useState, type ReactNode } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { vi } from "vitest";
import { sessionEpoch } from "@/lib/api";
import { FeatureFlagProvider } from "@/lib/featureFlags";
import { AuthContext } from "@/providers/AuthProvider";
import { UnitContext } from "@/providers/UnitProvider";
import type { Me, Unit } from "@/lib/types";

/** Existing domain tests start after a successful policy response. New readiness tests use
 * renderFlagHarness and the real deferred API response instead. */
export function ResolvedFlagFixture({ children, familyId, userId = "user-a", role = "owner", isPersonal = true, flags }: {
  children: ReactNode; familyId: string; userId?: string; role?: Unit["role"]; isPersonal?: boolean; flags?: Record<string, boolean>;
}) {
  const client = useQueryClient();
  useState(() => {
    client.setQueryData(["feature-flags", userId, sessionEpoch(), familyId], flags ?? {
      documents: true, labs: true, family_history: true, genetics: true, email_in: true,
      lab_extraction: true, imaging_viewer: true,
    });
    return null;
  });
  const unit: Unit = { id: familyId, name: "Fixture family", is_personal: isPersonal, role };
  const user = { id: userId, units: [unit], hidden_features: [], onboarding: {}, favorite_hubs: [], is_demo: false } as unknown as Me;
  return <AuthContext.Provider value={{ user, loading: false, sessionUnverified: false,
    login: vi.fn(), completeTwofa: vi.fn(), loginWithPasskey: vi.fn(), logout: vi.fn(), refreshUser: vi.fn(), setFeatureVisibility: vi.fn() }}>
    <UnitContext.Provider value={{ units: [unit], activeUnit: unit, setActiveUnitId: vi.fn() }}>
      <FeatureFlagProvider>{children}</FeatureFlagProvider>
    </UnitContext.Provider>
  </AuthContext.Provider>;
}
