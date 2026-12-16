/** Seat-derived unit capabilities — "is this effectively a one-person unit?".
 *
 *  Drives the solo declutter: a unit whose plan allows only 1 tracked person / 1 login
 *  (and which actually holds no more — downgrade never deletes, so a family that shrank
 *  its plan keeps every surface while extra people/logins exist) hides the surfaces that
 *  only make sense with more: the People list/tree ("My profile" instead), add-person
 *  CTAs, and login-invite affordances. Data-aware on purpose: gate on capability AND
 *  current contents, never hide existing people.
 *
 *  Cross-platform twin: Android `ui/Capabilities.kt` ↔ iOS `UI/Capabilities.swift` —
 *  keep the predicates identical.
 *
 *  The predicates themselves are pure and live in `./solo` (no React/TanStack imports);
 *  re-exported here for existing importers.
 */
import { useQuery } from "@tanstack/react-query";
import { api } from "./api";
import { soloMembers, soloUsers, type UnitUsage } from "./solo";
import { useUnit } from "@/providers/UnitProvider";

export { soloMembers, soloUsers };
export type { UnitUsage };

/** The active unit's seat capabilities (shares the ["usage", familyId] cache the
 *  Settings plan card and quota banner already use). Defaults to NOT solo while
 *  loading, so nothing flickers away and an error never hides a surface. */
export function useUnitCapabilities(): { soloMembers: boolean; soloUsers: boolean } {
  const { activeUnit } = useUnit();
  const usage = useQuery({
    queryKey: ["usage", activeUnit?.id],
    queryFn: () => api.unitUsage(activeUnit!.id),
    enabled: !!activeUnit,
  });
  return { soloMembers: soloMembers(usage.data), soloUsers: soloUsers(usage.data) };
}
