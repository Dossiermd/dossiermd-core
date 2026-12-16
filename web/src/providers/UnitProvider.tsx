import { createContext, useContext, useEffect, useLayoutEffect, useMemo, useState, type ReactNode } from "react";
import { useRecordExplanationCacheLifecycle } from "@/lib/useRecordExplanationCacheLifecycle";
import { adoptRetainedWriteScope } from "@/lib/useFormWrite";
import type { Unit } from "@/lib/types";
import { useQueryClient } from "@tanstack/react-query";
import { useAuth } from "./AuthProvider";
import { LOCAL_PHI_CLEARED_EVENT, sessionEpoch } from "@/lib/api";

interface UnitContextValue {
  units: Unit[];
  activeUnit: Unit | null;
  setActiveUnitId: (id: string) => void;
}

// Exported so stories/tests can inject a mock unit context (see .storybook/withApp.tsx).
// App code uses useUnit().
export const UnitContext = createContext<UnitContextValue | null>(null);
const KEY = "mm-active-unit";

export function UnitProvider({ children }: { children: ReactNode }) {
  const { user, setSettingsFamily } = useAuth();
  const queryClient = useQueryClient();
  const units = user?.units ?? [];
  const [activeId, setActiveId] = useState<string | null>(() => {
    try { return localStorage.getItem(KEY); } catch { return null; }
  });

  const activeUnit = useMemo(() => {
    if (units.length === 0) return null;
    const stored = units.find((u) => u.id === activeId);
    if (stored) return stored;
    return units.find((u) => u.is_personal) ?? units[0];
  }, [units, activeId]);

  // Retire queued Settings intents before a newly selected family's controls can dispatch.
  useLayoutEffect(() => {
    setSettingsFamily?.(activeUnit?.id ?? null);
    return () => setSettingsFamily?.(null);
  }, [setSettingsFamily, activeUnit?.id]);

  // Fresh preference receipts contain a new units array even when policy inputs are identical.
  // Revalidate actual membership/role changes, not an unchanged snapshot's object identity.
  const policyUnits = JSON.stringify(user?.units);
  useEffect(() => {
    void queryClient.resetQueries({ queryKey: ["feature-flags"] });
  }, [queryClient, user?.id, user?.country, policyUnits, activeUnit?.id]);

  useRecordExplanationCacheLifecycle(user?.id, activeUnit?.id);
  // Another user or family erases every write attempt kept across unmount (useFormWrite).
  useLayoutEffect(() => { adoptRetainedWriteScope(user?.id, activeUnit?.id); }, [user?.id, activeUnit?.id]);

  // A session boundary removes the stored id (LOCAL_PHI_KEYS); drop the remembered one too, so the
  // next account starts on its own default family.
  useEffect(() => {
    const clear = () => setActiveId(null);
    window.addEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
    return () => window.removeEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
  }, []);

  const setActiveUnitId = (id: string) => {
    // Reset before publishing the selection: an earlier visit cannot admit work.
    void queryClient.resetQueries({ queryKey: ["feature-flags", user?.id, sessionEpoch(), id], exact: true });
    setActiveId(id);
    // Only a deliberate choice is stored, so nothing writes it back after a session boundary.
    try { localStorage.setItem(KEY, id); } catch { /* Selection stays in memory. */ }
  };

  return (
    <UnitContext.Provider value={{ units, activeUnit, setActiveUnitId }}>
      {children}
    </UnitContext.Provider>
  );
}

export function useUnit() {
  const ctx = useContext(UnitContext);
  if (!ctx) throw new Error("useUnit must be used within UnitProvider");
  return ctx;
}
