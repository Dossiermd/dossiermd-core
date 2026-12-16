/**
 * The key of a "Save to my foods / supplements" catalogue parent for the next save:
 * - a definitively REFUSED parent filed nothing: a new key (refused wins over everything);
 * - a CONFIRMED parent is kept ONLY for the same entry attempt (the same entry key — a Retry or a
 *   correction of that entry): its item exists, so that entry never files a second row. Any new
 *   entry (Park → "Start a new entry", another item) gets a new key and a new parent POST;
 * - an unconfirmed parent's key is reused ONLY for a byte-identical body (a retry or a Start new of
 *   the same item replays it — never a duplicate); an edited body mints a new key, since a reused
 *   key would make the server replay the OLD item and drop the edit silently.
 * Bodies compare by a key-sorted canonical JSON, so key order never matters.
 * TWIN: Android ui/WriteDialogs.kt nextCatalogParentKey / iOS UI/WriteSubmit.swift
 * nextCatalogParentKey.
 */
export function nextCatalogParentKey<B>(
  prior: { key: string; body: B; refused?: boolean; confirmedId?: string | null; entryKey?: string | null } | null | undefined,
  body: B,
  entryKey: string | null | undefined,
  mint: () => string,
): string {
  if (!prior || prior.refused) return mint();
  if (prior.confirmedId) return entryKey && entryKey === prior.entryKey ? prior.key : mint();
  return canonicalJson(prior.body) === canonicalJson(body) ? prior.key : mint();
}

/** JSON with every object's keys sorted (recursively): the byte-identity used to compare bodies. */
export function canonicalJson(value: unknown): string {
  return JSON.stringify(value, (_key, v: unknown) =>
    v && typeof v === "object" && !Array.isArray(v)
      ? Object.fromEntries(Object.entries(v as Record<string, unknown>).sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0)))
      : v);
}
