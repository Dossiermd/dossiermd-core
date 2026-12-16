/**
 * The exporting user's unit system (metric / imperial), carried for the sections that
 * render numbers.
 *
 * Web reads this from the live account through `UnitProvider` — a module the viewer's build
 * firewall forbids (it is session-scoped and API-backed), so the archive's snapshot
 * (`viewer_context.user.unit_system`) is provided here instead, under a viewer-local
 * context. `null` means the archive didn't say: sections then fall back to the value stored
 * on each row, never to a guess.
 *
 * The other two rendering prefs (timezone, temperature unit) are module-level in web's
 * `lib/utils` — `main.tsx` sets them from the same snapshot at boot.
 */
import { createContext, useContext, type ReactNode } from "react";

export type UnitSystem = "metric" | "imperial" | null;

const UnitSystemContext = createContext<UnitSystem>(null);

export function UnitSystemProvider({
  value,
  children,
}: {
  value: UnitSystem;
  children: ReactNode;
}) {
  return <UnitSystemContext.Provider value={value}>{children}</UnitSystemContext.Provider>;
}

export function useUnitSystem(): UnitSystem {
  return useContext(UnitSystemContext);
}
