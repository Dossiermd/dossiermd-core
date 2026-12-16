// TWIN: app/services/return_destinations.py ↔ Android ui/ReturnDestinations.kt
// ↔ iOS App/ReturnDestinations.swift. Shared vectors: tests/fixtures/return_destinations_v1.json.
import { COUNTRIES } from "./countries";

export type PathPurpose = "return" | "region";
// contextSubjectId: whose family history a contextual person page was opened from;
// null everywhere but /people/{id}?historySubject=<id>. A read selector, never a permission.
type ReturnRoute = { flags: readonly string[]; memberId: string | null; contextSubjectId: string | null; writeOnly: boolean };
const PERSON = /^\/people\/[A-Za-z0-9-]{1,128}$/;
const ID = /^[A-Za-z0-9-]{1,128}$/;
const HUB = /^(?:[A-Za-z0-9-]{1,128}|r%3A[A-Za-z0-9-]{1,128}%3A[0-9]+)$/;
const CONTROL = /[\u0000-\u001f\u007f-\u009f\\]/;
const OPTIONAL: Record<string, string | null> = {
  measurements: null, journal: "journal", assessments: "assessments", episodes: "episodes",
  screening: "screening", treatments: "treatments", genetics: "genetics", newborn: "newborn",
  "year-review": "year_review", sleep: "sleep", cycle: "cycle", intimacy: "intimacy_log", pregnancy: "pregnancy",
  growth: "growth", immunizations: "immunizations", travel: "travel", history: null, labs: "labs",
  nutrition: "nutrition", "nutrition/trends": "nutrition", exercise: "exercise",
  "exercise/strength": "exercise", "exercise/cardio": "exercise", "exercise/classes": "exercise_classes",
  "exercise/sport": "exercise", supplements: "supplements", medications: "medications", allergies: null,
};
const FIXED: Record<string, string | null> = {
  "/": null, people: null, caregiver: "caregiver", calendar: null, reminders: null,
  "measurements/table": null, reports: "reports", hubs: "condition_hubs", pedigree: "family_history",
  "care-team": "care_team", insurance: "insurance", "data-quality": "data_quality", assistant: "assistant",
  integrations: null, "import-data": null, "your-data": null, documents: "documents",
  "documents/extract": "lab_extraction", inbox: null, "family-history": "family_history",
  connections: "connections", notifications: null, users: null, sharing: null, settings: null, plan: null,
  security: null, developer: null, audit: null, support: "support", "reports/print": "reports",
  "ai-assistants": "mcp_connector", "connect/authorize": null,
};
const REQUIRED: Record<string, string | null> = {
  people: null, calendar: null, emergency: null, log: null, condition: "condition_hubs",
  documents: "documents", collections: "documents", inbox: null, connections: null,
};
// These pages read useMemberRoute; Calendar/Reports read the same bounded query directly.
const MEMBER_QUERY = new Set([...Object.keys(OPTIONAL), "measurements/table", "documents", "family-history", "calendar", "reports", "reports/print"]);

function routeFor(pathname: string, query: URLSearchParams): ReturnRoute | null {
  const key = pathname === "/" ? "/" : pathname.slice(1);
  let flag: string | null;
  let memberId: string | null = null;
  if (Object.prototype.hasOwnProperty.call(FIXED, key)) flag = FIXED[key];
  else if (Object.prototype.hasOwnProperty.call(OPTIONAL, key)) flag = OPTIONAL[key];
  else {
    const parts = key.split("/");
    const last = parts.pop()!;
    const base = parts.join("/");
    if (Object.prototype.hasOwnProperty.call(OPTIONAL, base) && ID.test(last)) {
      flag = OPTIONAL[base]; memberId = last;
    } else if (Object.prototype.hasOwnProperty.call(REQUIRED, base) && ID.test(last)) {
      flag = REQUIRED[base];
      if (base === "people" || base === "emergency") memberId = last;
    } else if ((base === "hubs" && HUB.test(last)) ||
      (last === "print" && parts.length === 2 && parts[0] === "hubs" && HUB.test(parts[1]))) {
      return { flags: base === "hubs" ? ["condition_hubs"] : ["condition_hubs", "reports"], memberId: null, contextSubjectId: null, writeOnly: false };
    } else return null;
  }
  if (key === "cycle" || /^cycle\/[A-Za-z0-9-]{1,128}$/.test(key))
    flag = query.getAll("view").length === 1 && query.get("view") === "intimacy" ? "intimacy_log" : "cycle";
  if (!memberId && permitsMember(pathname)) memberId = single(query, "member", v => ID.test(v));
  const contextSubjectId = PERSON.test(pathname) ? single(query, "historySubject", v => ID.test(v)) : null;
  return { flags: flag ? [flag] : [], memberId, contextSubjectId, writeOnly: key.startsWith("log/") || key === "documents/extract" };
}

function permitsMember(path: string): boolean {
  const key = path.slice(1);
  return MEMBER_QUERY.has(key) || Object.keys(OPTIONAL).some(base => key.startsWith(base + "/") && ID.test(key.slice(base.length + 1))) || /^calendar\/[A-Za-z0-9-]{1,128}$/.test(key);
}

function single(query: URLSearchParams, key: string, valid: (value: string) => boolean): string | null {
  const values = query.getAll(key);
  return values.length === 1 && valid(values[0]) ? values[0] : null;
}

function hubWindow(value: string): boolean {
  if (/^(7d|14d|30d|90d|1y|all)$/.test(value)) return true;
  const dates = value.split("..");
  return dates.length === 2 && dates.every(date => {
    if (!/^[0-9]{4}-[0-9]{2}-[0-9]{2}$/.test(date) || date.startsWith("0000")) return false;
    const parsed = new Date(date + "T00:00:00Z");
    return Number.isFinite(parsed.getTime()) && parsed.toISOString().slice(0, 10) === date;
  }) && dates[0] <= dates[1];
}

// null distinguishes refused input from a valid, explicit Home destination.
function parsePath(raw: unknown, origin: string, purpose: PathPurpose): string | null {
  if (typeof raw !== "string" || !raw || raw.trim() !== raw || CONTROL.test(raw) ||
    !raw.startsWith("/") || raw.startsWith("//")) return null;
  try {
    // encodeURIComponent also refuses unpaired UTF-16 surrogates.
    if (encodeURIComponent(raw).replace(/%[0-9A-F]{2}|./g, "x").length > 2048) return null;
    const decoded = decodeURIComponent(raw);
    if (CONTROL.test(decoded)) return null;
    const rawPath = raw.split(/[?#]/, 1)[0];
    const decodedPath = decodeURIComponent(rawPath);
    if (/%(?:2f|3f|23)/i.test(rawPath) || decodedPath.includes("%") ||
      decodedPath.startsWith("//") || decodedPath.split("/").some(p => p === "." || p === "..")) return null;
    const base = new URL(origin);
    if (!["http:", "https:"].includes(base.protocol) || base.username || base.password ||
      base.pathname !== "/" || base.search || base.hash) return null;
    const parsed = new URL(raw, base);
    if (parsed.origin !== base.origin || parsed.username || parsed.password) return null;
    let path = rawPath.replace(/%3a/gi, "%3A");
    if (path === "/dashboard" || path === "/digest") path = "/";
    const ceremony = purpose === "region" && (path === "/login" || path === "/register");
    if (!ceremony && !routeFor(path, parsed.searchParams)) return null;
    const query = new URLSearchParams();
    const keep = (key: string, valid: (value: string) => boolean) => {
      const value = single(parsed.searchParams, key, valid);
      if (value !== null) query.set(key, value);
    };
    if (ceremony) {
      keep("region", v => /^(eu|us)$/.test(v));
      keep("plan", v => /^(personal|family)$/.test(v));
      keep("ref", v => /^[A-Za-z0-9_-]{1,20}$/.test(v));
      keep("country", v => COUNTRIES.some(c => c.code === v));
      const next = single(parsed.searchParams, "next", () => true);
      if (next !== null) query.set("next", safeAppPath(next, origin));
    } else {
      if (permitsMember(path)) keep("member", v => ID.test(v));
      // A relative opened from family history keeps whose history it is.
      if (PERSON.test(path)) keep("historySubject", v => ID.test(v));
      if (/^\/measurements(?:\/[^/]+)?$/.test(path)) keep("metric", v => /^[A-Za-z0-9_-]{1,64}$/.test(v));
      if (/^\/cycle(?:\/[^/]+)?$/.test(path)) keep("view", v => v === "intimacy");
      // The AI-assistant consent page (2026-11-12): only its pending OAuth request handle.
      if (path === "/connect/authorize") keep("request", v => /^[A-Za-z0-9_-]{1,128}$/.test(v));
      if (path === "/reports" || path === "/reports/print") {
        const window = single(parsed.searchParams, "window", v => /^[0-9]+$/.test(v) && Number(v) >= 7 && Number(v) <= 365);
        if (window !== null) query.set("window", String(Number(window)));
      }
      if (/^\/hubs\/[^/]+\/print$/.test(path)) keep("window", hubWindow);
    }
    const hash = path === "/settings" && parsed.hash === "#plan" ? "#plan" : "";
    const result = path + (query.size ? "?" + query.toString() : "") + hash;
    // TWIN: all four policies bound the canonical output as well as the input.
    if (encodeURIComponent(result).replace(/%[0-9A-F]{2}|./g, "x").length > 2048) return null;
    return new URL(result, base).origin === base.origin ? result : null;
  } catch { return null; }
}

export function safeAppPath(raw: unknown, origin: string, purpose: PathPurpose = "return"): string {
  return parsePath(raw, origin, purpose) ?? "/";
}

export function resolveReturnPath(next: unknown, stateFrom: unknown, origin: string): string {
  return parsePath(next, origin, "return") ?? parsePath(stateFrom, origin, "return") ?? "/";
}

export function registeredReturnRoute(path: string): ReturnRoute | null {
  const canonical = parsePath(path, "https://return.invalid", "return");
  if (canonical === null) return null;
  const parsed = new URL(canonical, "https://return.invalid");
  return routeFor(parsed.pathname, parsed.searchParams);
}

export function authEntryPath(kind: "login" | "register" | "forgot" | "recover" | "reset", destination: string, origin: string): string {
  return `/${kind}?${new URLSearchParams({ next: safeAppPath(destination, origin) })}`;
}
