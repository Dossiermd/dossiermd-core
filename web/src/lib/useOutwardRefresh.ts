/**
 * Device-sealed outward sharing: background preparation on this device.
 *
 * When the tab becomes visible with the family's vault unlocked here, at most once every six
 * hours, read `/outward/pending` and prepare each scheduled run and emergency snapshot it
 * names, one at a time. Never blocks the page, never prompts, never retries by itself: an item
 * that fails stays on the server's list for the next visit (or another device). Nothing it
 * handles is kept: each key is unwrapped, used and wiped inside one item.
 */
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect } from "react";
import { api } from "./api";
import { familySealsOutward, prepareEmergencySnapshot, prepareScheduleRun, rekeyEmergencyGrant } from "./outwardFlows";
import { holdsPrivateFamilyKey } from "./vaultCustody";

export const OUTWARD_REFRESH_INTERVAL_MS = 6 * 60 * 60 * 1000;

/** The last pass per family, in this tab's memory only. */
const lastRun = new Map<string, number>();
let running: Promise<void> | null = null;

/** Test seam: forget every family's last pass. */
export function resetOutwardRefresh(): void {
  lastRun.clear();
  running = null;
}

/** One pass for one family. Resolves when every pending item has been tried; never rejects. */
export async function runOutwardRefresh(
  familyId: string,
  now = Date.now(),
  owner: { id: string; email: string } | null = null,
): Promise<{ prepared: number; failed: number }> {
  const last = lastRun.get(familyId);
  if (last !== undefined && now - last < OUTWARD_REFRESH_INTERVAL_MS) return { prepared: 0, failed: 0 };
  if (!(await familySealsOutward(familyId))) return { prepared: 0, failed: 0 };
  lastRun.set(familyId, now);
  let prepared = 0;
  let failed = 0;
  try {
    const privateKeys = await holdsPrivateFamilyKey(familyId).catch(() => false);
    const pending = await api.outwardPending(familyId, privateKeys);
    for (const item of pending.schedules ?? []) {
      // A schedule that needs a new password waits for its owner ("New password").
      if (item.reason === "rekey_required") continue;
      try {
        await prepareScheduleRun(familyId, item.schedule_id, null);
        prepared += 1;
      } catch {
        failed += 1;
      }
    }
    let grants: Awaited<ReturnType<typeof api.listBreakGlassGrants>> | null = null;
    let connections: Awaited<ReturnType<typeof api.listConnections>> | null = null;
    for (const item of pending.emergency ?? []) {
      try {
        if (item.reason === "rekey_required") {
          // A released (or never keyed) grant gets its next key epoch first.
          if (!owner) continue;
          grants ??= await api.listBreakGlassGrants(familyId);
          const grant = grants.find((g) => g.id.toLowerCase() === item.grant_id.toLowerCase());
          // Only the grant's creator may set its keys (`can_set_keys`); anyone else waits for them.
          if (!grant || !grant.can_set_keys) continue;
          // Keys only against the approval a person saved, checked against the connection's
          // other family as this device knows it. A refused check makes no keys
          // and is not retried until the next pass: the grant's row asks for a review.
          connections ??= await api.listConnections(familyId);
          const connection = connections.find((c) => c.id.toLowerCase() === grant.connection_id.toLowerCase());
          await rekeyEmergencyGrant({
            familyId,
            grant,
            owner,
            mode: { kind: "automatic", connectionFamilyId: connection?.other_family_id ?? null },
          });
        }
        await prepareEmergencySnapshot(familyId, item.grant_id, null, owner?.id ?? null);
        prepared += 1;
      } catch {
        failed += 1;
      }
    }
  } catch {
    failed += 1;
  }
  return { prepared, failed };
}

/** Mounted once in the signed-in shell. */
export function useOutwardRefresh(
  familyId: string | null | undefined,
  owner: { id: string; email: string } | null = null,
): void {
  const qc = useQueryClient();
  const ownerId = owner?.id ?? null;
  const ownerEmail = owner?.email ?? null;
  useEffect(() => {
    if (!familyId || typeof document === "undefined") return;
    const who = ownerId && ownerEmail ? { id: ownerId, email: ownerEmail } : null;
    const kick = () => {
      if (document.visibilityState !== "visible" || running) return;
      running = runOutwardRefresh(familyId, Date.now(), who)
        .then(({ prepared }) => {
          if (prepared > 0) {
            void qc.invalidateQueries({ queryKey: ["report-schedules", familyId] });
            void qc.invalidateQueries({ queryKey: ["break-glass-grants", familyId] });
          }
        })
        .finally(() => {
          running = null;
        });
    };
    kick();
    document.addEventListener("visibilitychange", kick);
    return () => document.removeEventListener("visibilitychange", kick);
  }, [familyId, ownerId, ownerEmail, qc]);
}

/** Whether this family's outward copies are sealed on this device (`tno_v3`, unlocked here). */
export function useSealsOutward(familyId: string | null | undefined): boolean {
  const q = useQuery({
    queryKey: ["outward-seals", familyId],
    queryFn: () => familySealsOutward(familyId!),
    enabled: !!familyId,
    staleTime: 60_000,
  });
  return q.data === true;
}
