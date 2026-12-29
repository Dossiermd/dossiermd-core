/**
 * What we may honestly SAY about a read, kept as a tagged value so a derivation cannot lose it.
 *
 * THE RULE: a negative claim about a person ("No active medications", "Nothing needs you today",
 * "None recorded") may only be rendered from `known`. `pending` and `unavailable` say "we can't
 * tell you yet". `(query.data ?? [])` is the one-line way to throw two of the three states away:
 * queries do not retry, so a REJECTED read is not loading either, and it fell through as "you have
 * none" — on the ICE card, to a paramedic, about a child on two inhalers, and on the home
 * as an all-clear over reads that never answered.
 *
 * TWINS: Android `ui/design/ReadFact.kt` / `ui/Screens.kt` RetainedRead and iOS
 * `UI/RetainedRead.swift` / `Screens/PersonSections.swift`.
 *
 * Pure on purpose — no TanStack import, only the structural `{isError, data}` slice of a query
 * result — because everything in `web/src/lib` is also the offline archive viewer's code.
 */
import { readFailure, type ReadFailure } from "./readFailure";

export type ReadState<T> =
  | { state: "pending" }
  | { state: "unavailable" }
  | { state: "known"; value: T };

/** The slice of a react-query result this needs. */
export interface ReadInput<TData> {
  isError: boolean;
  data: TData | undefined;
}

/**
 * A react-query result in the vocabulary above. The ONE conversion; never re-derive it.
 *
 * `isError` is checked only when there is NO data to show. A background refetch that fails over a
 * populated cache leaves `isError` true while `data` still holds what the user is looking at —
 * blanking it there would lose information we already hold. Stale data keeps rendering.
 */
export function readState<TData>(query: ReadInput<TData>): ReadState<TData>;
export function readState<TData, T>(
  query: ReadInput<TData>,
  select: (data: TData) => T,
): ReadState<T>;
export function readState<TData, T>(
  query: ReadInput<TData>,
  select?: (data: TData) => T,
): ReadState<T | TData> {
  if (query.data !== undefined)
    return { state: "known", value: select ? select(query.data) : query.data };
  return query.isError ? { state: "unavailable" } : { state: "pending" };
}

/**
 * `readState` for a read that DECIDES A WRITE. `readState` keeps cached data after a failed
 * re-read — right for display — but here the cached value chooses what a tap writes: after the
 * user's own dose, a failed today's re-read left "0/1 today" and a live Log dose (an invitation to
 * a second dose), and a failed history re-read left stale cells choosing add vs remove.
 * Twin of Android's `isSuccess` write gates (`SupplementsScreen`'s `ready = … todayIntakes?.isSuccess
 * == true`, `TravelScreen`).
 */
export function currentRead<T>(query: ReadInput<T> & { isFetching?: boolean }): ReadState<T> {
  return query.isError ? { state: "unavailable" } : query.isFetching ? { state: "pending" } : readState(query);
}

// Twins: Android ui/Screens.kt RetainedRead ↔ iOS UI/RetainedRead.swift.
export type ReadPresentationInput<T> = ReadInput<T> & {
  error?: unknown; isFetching?: boolean; dataUpdatedAt?: number;
};

export function readPresentation<T>(query: ReadPresentationInput<T>): {
  fact: ReadState<T>; failure?: ReadFailure; refreshing: boolean; succeededAt?: number;
} {
  const failure = query.isError ? readFailure(query.error) : undefined;
  const revoked = failure?.kind === "denied" || failure?.kind === "removed";
  return {
    fact: revoked ? { state: "unavailable" } : readState(query),
    failure,
    refreshing: !!query.isFetching,
    succeededAt: !revoked && query.data !== undefined && (query.dataUpdatedAt ?? 0) > 0
      ? query.dataUpdatedAt : undefined,
  };
}

// Fixed copy twins: Android ui/ReadFailure.kt ↔ iOS UI/ReadFailure.swift.
export const retainedReadMessage = (subject: string) =>
  `Couldn't refresh ${subject}. Showing the last information that loaded.`;

export function readFailureMessage(failure: ReadFailure): string {
  switch (failure.kind) {
    case "connection": return "Couldn't reach DossierMD. Check your connection and try again.";
    case "server": return "DossierMD couldn't load this information. Try again.";
    case "denied": return "You don't have access to this information.";
    case "removed": return "This information is no longer available.";
    case "unavailable": return "This information couldn't be loaded. Try again.";
    case "keysChanged": return "This family's keys changed and this device could not get the new ones. Try again.";
  }
}

/** Derive from a known value; pending/unavailable pass through untouched — which is the point. */
export function mapReadState<T, R>(read: ReadState<T>, transform: (value: T) => R): ReadState<R> {
  return read.state === "known" ? { state: "known", value: transform(read.value) } : read;
}

/** Has ANY of these reads landed? */
export const anyKnown = (...reads: ReadState<unknown>[]) => reads.some((r) => r.state === "known");

/**
 * Are ALL of these reads known? The gate for a claim that needs every one of them — "nothing
 * needs you" is only true if every list it was checked against actually answered.
 *
 * A failure OUTRANKS a pending read: once one input has failed the combination can never become
 * known, so "still checking" would promise an answer that is not coming. With no reads at all the
 * answer is vacuously known, so a gate over an empty set never sticks on "Checking".
 * TWIN: Android `ReadFact.kt` `allKnown`.
 */
export function allKnown(...reads: ReadState<unknown>[]): ReadState<void> {
  if (reads.some((r) => r.state === "unavailable")) return { state: "unavailable" };
  if (reads.some((r) => r.state === "pending")) return { state: "pending" };
  return { state: "known", value: undefined };
}

/**
 * On screen, when a section's read failed. `subject` names the LIST ("your medications"), not the
 * screen, because what the reader needs to know is WHICH claim is missing.
 * TWIN: Android `design/ReadFact.kt` `ReadFactSection`.
 */
export const sectionReadError = (subject: string) =>
  `We can't tell you about ${subject} yet — this didn't load. Nothing has been lost.`;
