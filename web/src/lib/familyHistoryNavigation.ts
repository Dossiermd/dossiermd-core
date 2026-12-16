/*
 * Family-history subject navigation. Pure: shared by the web app and the offline
 * viewer (a viewer build input).
 *
 * The history page pins its subject in `/family-history?member=<subject>`; a relative opened
 * from it is `/people/<relative>?historySubject=<subject>`, which must NOT change the global
 * selection. Selectors are single-valued, ID-shaped and then checked against the CURRENT
 * family roster before any dependent read mounts. Path constructors take already-validated ids and do no decoding.
 * Native counterparts: Android `ui/PersonNavigation.kt`, iOS `App/RouteBuilder.swift`.
 */

// Bounds charset and length only (UUIDs in practice; fixtures use `mem_…`); membership of the
// CURRENT roster is the authority. A return destination (`lib/returnDestinations.ts`) keeps
// only its own stricter grammar.
const ID = /^[A-Za-z0-9_-]{1,128}$/;

export const familyHistoryReturnPath = (subjectId: string): string =>
  `/family-history?member=${encodeURIComponent(subjectId)}`;

export const familyHistoryPersonPath = (relativeId: string, subjectId: string): string =>
  `/people/${encodeURIComponent(relativeId)}?historySubject=${encodeURIComponent(subjectId)}`;

export type RosterSelector = { state: "absent" } | { state: "invalid" } | { state: "valid"; id: string };

/** A single-valued, ID-shaped `key` that names someone on `memberIds`. Duplicates, malformed
 *  values and people outside the roster are all `invalid` — never silently replaced. */
export function rosterSelector(
  search: URLSearchParams,
  key: string,
  memberIds: readonly string[],
): RosterSelector {
  const values = search.getAll(key);
  if (values.length === 0) return { state: "absent" };
  const [id] = values;
  if (values.length !== 1 || !ID.test(id) || !memberIds.includes(id)) return { state: "invalid" };
  return { state: "valid", id };
}

/** The validated `historySubject` of a contextual person page, else null. */
export function contextualHistorySubject(
  search: URLSearchParams,
  memberIds: readonly string[],
): string | null {
  const selector = rosterSelector(search, "historySubject", memberIds);
  return selector.state === "valid" ? selector.id : null;
}

export const familyHistoryBackLabel = (subjectName: string): string =>
  `Back to ${subjectName}'s family history`;

export type PersonHistoryContext =
  | { state: "none" }
  | { state: "unresolved" }
  | { state: "valid"; relativeId: string; subjectId: string };

/** The family-history context of the CURRENT route, for chrome that must show the pinned subject
 *  (the header): `none` off a contextual person page, `unresolved` while the roster is unknown or
 *  either id is not on it (show neutral chrome, never a misleading person), else both ids. */
export function personHistoryContext(
  pathname: string,
  search: URLSearchParams,
  memberIds: readonly string[],
): PersonHistoryContext {
  const match = /^\/people\/([A-Za-z0-9_-]{1,128})$/.exec(pathname);
  if (!match || !search.has("historySubject")) return { state: "none" };
  const subjectId = contextualHistorySubject(search, memberIds);
  if (!subjectId || !memberIds.includes(match[1])) return { state: "unresolved" };
  return { state: "valid", relativeId: match[1], subjectId };
}
