import { createContext, useContext, useEffect, useState, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { api, sessionEpoch, SESSION_ENDED_EVENT } from "@/lib/api";
import { BROWSER_BOUNDARY_EVENT } from "@/lib/browserSession";
import { useRegimenEventDisplay } from "@/lib/useRegimenEventDisplay";
import { readFailure } from "@/lib/readFailure";
import type { CalendarEvent, Supplement } from "@/lib/types";
import { AuthContext } from "@/providers/AuthProvider";
import { LoadError } from "@/components/ui/feedback";

const neutral = (event: CalendarEvent) => ({ title: event.title, keptPrivate: false });
const RegimenDisplayContext = createContext({ familyId: "", selfId: null as string | null,
  unlocked: false, display: neutral, ownRows: [] as Supplement[] | null, feedback: null as ReactNode });
const NO_ROWS: Supplement[] = [];
export const useLiveRegimenDisplay = () => useContext(RegimenDisplayContext);

/** TWIN: Android ui/RegimenDisplayOwner.kt / iOS UI/RegimenDisplayOwner.swift.
 * One mounted read shared by an agenda, its grid and its dialogs; never writes enriched DTOs. */
export function RegimenEventDisplayProvider({ familyId, children }: { familyId: string; children: ReactNode }) {
  const parent = useLiveRegimenDisplay();
  return parent.familyId === familyId ? children : <OwnedRegimenDisplay familyId={familyId}>{children}</OwnedRegimenDisplay>;
}
function OwnedRegimenDisplay({ familyId, children }: { familyId: string; children: ReactNode }) {
  const auth = useContext(AuthContext);
  const userId = auth?.user?.id ?? "";
  const identity = JSON.stringify([userId, familyId, sessionEpoch()]);
  const [retired, setRetired] = useState<string | null>(null);
  // TWIN: native owner denials survive refresh signals; only Retry or a new identity clears them.
  const [denied, setDenied] = useState<{ identity: string; source: "roster" | "regimen" } | null>(null);
  const deniedHere = denied?.identity === identity;
  if (denied && !deniedHere) setDenied(null);
  useEffect(() => {
    const retire = () => setRetired(JSON.stringify([userId, familyId, sessionEpoch()]));
    window.addEventListener(SESSION_ENDED_EVENT, retire);
    window.addEventListener(BROWSER_BOUNDARY_EVENT, retire);
    return () => { window.removeEventListener(SESSION_ENDED_EVENT, retire); window.removeEventListener(BROWSER_BOUNDARY_EVENT, retire); };
  }, [identity, userId, familyId]);
  const sessionUnlocked = !!userId && !auth?.loading && !auth?.sessionUnverified && retired !== identity;
  // The header's active-person helper falls back to roster[0]; that is never self authority.
  const roster = useQuery({ queryKey: ["members", familyId, "regimen-display", userId, sessionEpoch()],
    queryFn: () => api.listMembers(familyId), enabled: sessionUnlocked && !!familyId && !deniedHere });
  // A denied refetch retains data in TanStack; that roster can no longer establish authority.
  const rosterFailure = roster.error ? readFailure(roster.error) : null;
  const rosterDenied = rosterFailure?.kind === "denied";
  const unlocked = sessionUnlocked && !rosterDenied && !deniedHere;
  const selfId = unlocked ? (roster.data?.find(m => m.user_id === userId)?.id ??
    roster.data?.find(m => m.is_self)?.id ?? null) : null;
  // Observe the existing local-write/SSE/reconnect invalidations. Only a revision is cached;
  // private rows stay in the mounted adapter. TWIN: native SupplementsRefresh subscribers.
  const refresh = useQuery({ queryKey: ["supplements", familyId, selfId, "regimen-display", userId, sessionEpoch()],
    queryFn: ({ client, queryKey }) => (client.getQueryData<number>(queryKey) ?? 0) + 1,
    enabled: unlocked && !!selfId, gcTime: 0 });
  const read = useRegimenEventDisplay({ userId, familyId, selfMemberId: selfId,
    generation: sessionEpoch(), unlocked: unlocked && refresh.data !== undefined, countsOnly: false,
    refreshRevision: refresh.data ?? 0 });
  if (!deniedHere && (rosterDenied || read.failure?.kind === "denied")) {
    setDenied({ identity, source: rosterDenied ? "roster" : "regimen" });
  }
  const failure = deniedHere ? { kind: "denied" as const } : rosterFailure ?? read.failure;
  const retry = () => {
    if (deniedHere ? denied.source === "roster" : !!rosterFailure) {
      void roster.refetch().then(result => {
        if (!result.error) { setDenied(current => current?.identity === identity ? null : current); read.retry(); }
      });
    } else { setDenied(null); read.retry(); }
  };
  // Null while unknown or failed; none to know without a sign-in or a linked person.
  const ownRows = !sessionUnlocked || (roster.isSuccess && !selfId) ? NO_ROWS : read.rows;
  const error = failure && <LoadError title={failure.kind === "denied" ? "Access to this record was rejected." : "Couldn't load private reminder details."}
    failure={failure} includeReason onRetry={retry} variant="inline" />;
  return <RegimenDisplayContext.Provider value={{ familyId, selfId, unlocked, display: read.display, ownRows, feedback: error }}>
    {error}{failure?.kind !== "denied" && children}
  </RegimenDisplayContext.Provider>;
}
