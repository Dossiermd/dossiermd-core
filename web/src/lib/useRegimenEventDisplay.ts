import { useEffect, useRef, useState } from "react";
import { api, sessionEpoch } from "./api";
import { readFailure, type ReadFailure } from "./readFailure";
import { regimenEventDisplay } from "./regimenDisplay";
import type { CalendarEvent, Supplement } from "./types";

export type RegimenDisplayScope = {
  userId: string; familyId: string; selfMemberId: string | null;
  generation: number; unlocked: boolean; countsOnly: boolean;
  refreshRevision?: number;
};

// TWIN: Android ui/RegimenEventDisplayState.kt / iOS UI/RegimenEventDisplayState.swift.
// Mounted memory only, never a query/vault cache.
// The caller supplies the session's self association and lock/authorization generation.
// A retired read stays retired across scope round trips; current denials clear rows and expose a denied read.
// Regimen changes advance refreshRevision via the provider's supplements invalidation signal.
export function useRegimenEventDisplay(scope: RegimenDisplayScope) {
  const { userId, familyId, selfMemberId, generation, unlocked, countsOnly, refreshRevision = 0 } = scope;
  const [attempt, setAttempt] = useState(0);
  const epoch = sessionEpoch();
  const key = JSON.stringify([userId, familyId, selfMemberId, generation, unlocked, countsOnly, epoch, refreshRevision, attempt]);
  const currentKey = useRef(key);
  currentKey.current = key;
  const [read, setRead] = useState<{ key: string; signal: AbortSignal; rows: Supplement[]; failure: ReadFailure | null } | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    const current = () => !controller.signal.aborted && currentKey.current === key && sessionEpoch() === epoch;
    setRead(null);
    if (unlocked && !countsOnly && selfMemberId) {
      void api.listSupplements(familyId, { member_id: selfMemberId, include_inactive: true }, controller.signal).then(
        rows => {
          if (current()) setRead({ key, signal, rows: rows.filter(row => row.member_id === selfMemberId), failure: null });
        },
        error => {
          if (!current()) return;
          setRead({ key, signal, rows: [], failure: readFailure(error) });
        },
      );
    }
    return () => controller.abort();
  }, [key, epoch, familyId, selfMemberId, unlocked, countsOnly]);
  // Withhold the previous owner DURING render, before effect cleanup or a new read.
  const rows = read?.key === key && !read.signal.aborted && unlocked && !countsOnly && epoch === sessionEpoch() ? read.rows : [];
  const failure = read?.key === key && !read.signal.aborted && epoch === sessionEpoch() ? read.failure : null;
  return {
    display: (event: CalendarEvent) => regimenEventDisplay(event,
      read && !read.signal.aborted && currentKey.current === key && sessionEpoch() === epoch
        ? rows.find(item => item.id === event.supplement_id && item.member_id === event.member_id) : null,
      selfMemberId, unlocked, countsOnly),
    /** The person's own rows, for a list on the same page; null until this read has answered. */
    rows: read?.key === key && !failure && !read.signal.aborted && unlocked && epoch === sessionEpoch() ? read.rows : null,
    error: failure !== null,
    failure,
    retry: () => setAttempt(value => value + 1),
  };
}
