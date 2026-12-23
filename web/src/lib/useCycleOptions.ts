/**
 * What the cycle engine must know before it may name a phase or predict anything: the person's
 * pregnancies and their contraception setting. Both have to be read. A failed or pending read is
 * neither "not pregnant" nor "ovulating", and a fertile window drawn over either is the most
 * consequential thing these pages could get wrong. The ONE place the web app reads them.
 * TWIN: the `statsBasis` in Android `ui/CycleScreen.kt` and iOS `Screens/CycleScreen.swift`.
 */
import { useQuery } from "@tanstack/react-query";
import { useMemo } from "react";
import { api } from "@/lib/api";
import { type CycleOptions, cycleOptionsFor } from "@/lib/cycle";
import { useOperatorFlagOff } from "@/lib/featureFlags";
import { historyWindow } from "@/lib/historyPage";
import { allKnown, mapReadState, type ReadState, readState } from "@/lib/readState";

export function useCycleOptions(familyId: string | undefined, memberId: string, enabled = true) {
  // With pregnancy tracking switched off by the operator, the server refuses the read for
  // everyone, so nobody's cycle would ever load. That is a known "none", as on the phones.
  const pregnancyOff = useOperatorFlagOff("pregnancy");
  const ready = enabled && !!familyId && !!memberId;
  const pregnanciesQ = useQuery({
    queryKey: ["pregnancies", familyId, memberId],
    queryFn: ({ signal }) => historyWindow((page) => api.listPregnancies(familyId!, memberId, page), signal),
    select: (history) => history.items,
    enabled: ready && !pregnancyOff,
  });
  const prefQ = useQuery({
    queryKey: ["cycle-preference", familyId, memberId],
    queryFn: () => api.getCyclePreference(familyId!, memberId),
    enabled: ready,
  });
  const pregnancies: ReadState<NonNullable<typeof pregnanciesQ.data>> = pregnancyOff
    ? { state: "known", value: [] }
    : readState(pregnanciesQ);
  const list = pregnancies.state === "known" ? pregnancies.value : undefined;
  const pref = prefQ.data;
  const value = useMemo(() => cycleOptionsFor(list ?? [], pref), [list, pref]);
  const options: ReadState<CycleOptions> = mapReadState(
    allKnown(pregnancies, readState(prefQ)),
    () => value,
  );
  return {
    /** Known only once both reads landed. */
    options,
    pregnancies,
    checking: pregnanciesQ.isFetching || prefQ.isFetching,
    retry: () => {
      if (!pregnancyOff && pregnanciesQ.data === undefined) void pregnanciesQ.refetch();
      if (prefQ.data === undefined) void prefQ.refetch();
    },
  };
}
