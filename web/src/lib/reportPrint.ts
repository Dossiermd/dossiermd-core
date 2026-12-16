/**
 * The print route's selection transport: ONE encoder/parser for
 * `/reports/print`, shared by the doctor flow (ReportShareDialog) and the Reports builder.
 *
 * The URL carries navigation selection only — the person, the explicit sections (empty only for a
 * hub-only print), repeated condition ids, an optional hub reference, an optional window and the
 * proposed expiry — never a report, review receipt, email, password, label or credential. The
 * print page re-reviews this exact selection (POST report-preview) before its deliberate Print.
 * The parser REJECTS anything malformed, unknown or mixed rather than filtering it away, so a
 * narrowed selection can never silently widen into the broader authenticated report.
 * Pure (viewer-safe): no API, storage or query import.
 */
import type { Schemas } from "@/lib/schema";
import { REPORT_SECTION_KEYS } from "./report";

export interface ReportPrintScope {
  familyId: string;
  memberId: string;
  selection: Schemas["ReportPreviewRequest"];
}

const PRINT_PATH = "/reports/print";
const KNOWN = new Set(["family", "member", "sections", "condition_ids", "hub_ref", "window", "expires_in_days"]);
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
// A saved hub id or a virtual one ("r:<record>:<n>").
const HUB_REF = /^[A-Za-z0-9:_-]{1,128}$/;
const ID = /^[A-Za-z0-9_-]{1,128}$/;

/** The print route for [scope]: every selection field explicit (sections even when all ticked). */
export function reportPrintUrl(scope: ReportPrintScope): string {
  const s = scope.selection;
  const params = new URLSearchParams();
  params.set("family", scope.familyId);
  params.set("member", scope.memberId);
  params.set("sections", (s.sections ?? []).join(","));
  for (const id of s.condition_ids ?? []) params.append("condition_ids", id);
  if (s.hub_ref) params.set("hub_ref", s.hub_ref);
  if (s.window_days != null) params.set("window", String(s.window_days));
  params.set("expires_in_days", String(s.expires_in_days));
  return `${PRINT_PATH}?${params.toString()}`;
}

/** A full-scope print URL (one this module wrote): the legacy ordinary print URL has no family. */
export function isFullScopePrintUrl(params: URLSearchParams): boolean {
  return params.has("family") || params.has("expires_in_days") || params.has("condition_ids") || params.has("hub_ref");
}

function boundedInt(raw: string | null, min: number, max: number): number | null | undefined {
  if (raw === null) return undefined;
  if (!/^[0-9]{1,3}$/.test(raw)) return null;
  const n = Number(raw);
  return n >= min && n <= max ? n : null;
}

function single(params: URLSearchParams, key: string): string | null | false {
  const all = params.getAll(key);
  if (all.length > 1) return false;
  return all[0] ?? null;
}

/** The selection a full-scope print URL carries, or null when anything is missing, unknown,
 *  malformed or contradictory (never a partial or widened selection). */
export function readReportPrintScope(params: URLSearchParams): ReportPrintScope | null {
  for (const key of params.keys()) if (!KNOWN.has(key)) return null;
  const familyId = single(params, "family");
  const memberId = single(params, "member");
  const rawSections = single(params, "sections");
  const hub = single(params, "hub_ref");
  const rawWindow = single(params, "window");
  const rawExpiry = single(params, "expires_in_days");
  if (familyId === false || memberId === false || rawSections === false || hub === false) return null;
  if (rawWindow === false || rawExpiry === false) return null;
  if (!familyId || !ID.test(familyId) || !memberId || !ID.test(memberId) || rawSections === null) return null;

  const sections = rawSections === "" ? [] : rawSections.split(",");
  if (sections.some((k) => !(REPORT_SECTION_KEYS as string[]).includes(k))) return null;
  if (new Set(sections).size !== sections.length) return null;

  const conditionIds = params.getAll("condition_ids");
  if (conditionIds.some((id) => !UUID.test(id))) return null;

  const hubRef = hub === null ? null : hub;
  if (hubRef !== null) {
    // Hub-only: no ordinary sections or conditions ride a hub print.
    if (!HUB_REF.test(hubRef) || sections.length > 0 || conditionIds.length > 0) return null;
  } else if (sections.length === 0) {
    return null;
  }

  const window = boundedInt(rawWindow, 7, 365);
  if (window === null) return null;
  const expiry = boundedInt(rawExpiry, 1, 365);
  if (expiry === null || expiry === undefined) return null;

  return {
    familyId,
    memberId,
    selection: {
      sections,
      condition_ids: conditionIds,
      hub_ref: hubRef,
      window_days: window ?? null,
      expires_in_days: expiry,
    },
  };
}
