import { safeAppPath } from "./returnDestinations";

// Data-residency regions. Each region is a FULLY ISOLATED
// deployment — own origin, own database, own keys, no shared accounts — so on the web,
// "selecting a region" means moving to that region's ORIGIN. The choice is remembered in
// localStorage; since storage is per-origin, a cross-origin switch carries the choice in
// a ?region= query param that the destination stamps into its own storage on arrival.
//
// TWIN: Android `data/Environments.kt` (ApiEnv) — same region ids/labels/hosts; change
// both together. Staging + localhost are region-less: no selector, never auto-redirect.
// The country steers (Europe from the US host, US from the Europe host) are web-only:
// Android/iOS do not offer signup.

export interface Region {
  id: string;
  label: string;
  origin: string;
}

export const REGIONS: Region[] = [
  { id: "eu", label: "Europe & UK", origin: "https://app.eu.dossiermd.com" },
  { id: "us", label: "United States", origin: "https://app.us.dossiermd.com" },
];

export const EUROPE_STEER_COUNTRIES = new Set([
  "AT", "BE", "BG", "HR", "CY", "CZ", "DK", "EE", "FI", "FR", "DE", "GR", "HU", "IE",
  "IT", "LV", "LT", "LU", "MT", "NL", "PL", "PT", "RO", "SK", "SI", "ES", "SE",
  "AX", "GF", "GP", "MQ", "RE", "YT", "MF", "IS", "LI", "NO", "GB", "CH", "JE", "GG", "IM", "GI",
]);

/** Offer Europe to a declared European country on the US signup service; never a gate. */
export function europeSteer(host: string, country: string): Region | null {
  return regionForHost(host)?.id === "us" && EUROPE_STEER_COUNTRIES.has(country.toUpperCase())
    ? REGIONS.find((r) => r.id === "eu") ?? null : null;
}

/** Offer the US to a declared US resident on the Europe signup service; never a gate. */
export function usSteer(host: string, country: string): Region | null {
  return regionForHost(host)?.id === "eu" && country.toUpperCase() === "US"
    ? REGIONS.find((r) => r.id === "us") ?? null : null;
}

const STORAGE_KEY = "dm.region";

/** The region an origin's host belongs to, or null for region-less hosts
 *  (staging, localhost, previews). */
export function regionForHost(host: string): Region | null {
  return REGIONS.find((r) => new URL(r.origin).host === host) ?? null;
}

export function storedRegionId(): string | null {
  try {
    return localStorage.getItem(STORAGE_KEY);
  } catch {
    return null; // storage disabled — feature degrades to "no memory"
  }
}

export function setStoredRegionId(id: string): void {
  try {
    localStorage.setItem(STORAGE_KEY, id);
  } catch {
    // storage disabled — the selector still works for this visit
  }
}

/**
 * Where (if anywhere) an auth page should send the browser, as an absolute URL — or
 * null to stay put. Pure so the loop-safety rules are unit-tested:
 *  - only ever redirects BETWEEN the two known prod origins (a region-less host —
 *    staging/localhost — never redirects, whatever storage says);
 *  - only when the preferred region differs from the current origin's region;
 *  - carries path + query and appends ?region=<id> so the destination origin can stamp
 *    its own storage (its localStorage is unreachable from here).
 */
export function regionRedirect(
  host: string,
  preferredId: string | null,
  pathAndSearch: string,
): string | null {
  const current = regionForHost(host);
  if (!current || !preferredId || preferredId === current.id) return null;
  const target = REGIONS.find((r) => r.id === preferredId);
  if (!target) return null;
  const safePath = safeAppPath(pathAndSearch, current.origin, "region");
  const url = new URL(safePath, target.origin);
  url.searchParams.set("region", target.id);
  return url.toString();
}

/** On-arrival stamp: persist a ?region= param when it names the CURRENT origin's region
 *  (the tail end of a cross-origin switch). Returns whether it stamped. */
export function stampRegionFromQuery(host: string, search: string): boolean {
  const current = regionForHost(host);
  if (!current) return false;
  const param = new URLSearchParams(search).get("region");
  if (param !== current.id) return false;
  setStoredRegionId(current.id);
  return true;
}
