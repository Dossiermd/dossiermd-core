import { describe, expect, it } from "vitest";
import vectors from "../../../tests/fixtures/return_destinations_v1.json";
import appSource from "../App.tsx?raw";
import cycleSource from "../pages/CyclePage.tsx?raw";
import { authEntryPath, registeredReturnRoute, resolveReturnPath, safeAppPath } from "./returnDestinations";

const origin = vectors.origin;

it.each(vectors.cases)("conforms and is idempotent: $input", row => {
  const safe = safeAppPath(row.input, origin);
  expect(safe).toBe(row.web);
  expect(encodeURIComponent(safe).replace(/%[0-9A-F]{2}|./g, "x").length).toBeLessThanOrEqual(2048);
  expect(safeAppPath(safe, origin)).toBe(safe);
  expect(new URL(safe, origin).origin).toBe(origin);
});

it.each([null, undefined, 3, {}, [], true, "\ud800"])("refuses non-path input %s", raw => {
  expect(safeAppPath(raw, origin)).toBe("/");
});

it("distinguishes valid Home from invalid explicit next in return precedence", () => {
  expect(resolveReturnPath("/", "/people", origin)).toBe("/");
  expect(resolveReturnPath("//evil.test", "/people", origin)).toBe("/people");
  expect(resolveReturnPath(["/people", "/calendar"], "/settings#plan", origin)).toBe("/settings#plan");
  expect(resolveReturnPath(null, "/gift/proof", origin)).toBe("/");
  expect(resolveReturnPath("/dashboard", "/people", origin)).toBe("/");
});

it.each(["login", "register", "forgot", "recover", "reset"] as const)("constructs only safe %s entries", kind => {
  expect(authEntryPath(kind, "/measurements?metric=glucose&token=proof", origin))
    .toBe(`/${kind}?next=%2Fmeasurements%3Fmetric%3Dglucose`);
  expect(authEntryPath(kind, "//evil.test", origin)).toBe(`/${kind}?next=%2F`);
});

describe("region ceremony query policy", () => {
  it.each(["login", "register"])("bounds the canonical %s URL and keeps it idempotent", kind => {
    for (const canonicalBytes of [2047, 2048, 2049, 2052]) {
      // Escaping the nested hub separators expands this input by four ASCII bytes.
      const prefix = `/${kind}?next=/hubs/r%253Arec%253A`;
      const suffix = "1".repeat(canonicalBytes - prefix.length - 4);
      const raw = prefix + suffix;
      expect(raw.length).toBe(canonicalBytes - 4);
      const expected = canonicalBytes <= 2048 ? `/${kind}?next=%2Fhubs%2Fr%253Arec%253A${suffix}` : "/";
      const safe = safeAppPath(raw, origin, "region");
      expect(safe).toBe(expected);
      expect(safe.length).toBeLessThanOrEqual(2048); // All characters here are ASCII.
      expect(safeAppPath(safe, origin, "region")).toBe(safe);
    }
  });

  it("keeps typed fields and exactly one return-mode next", () => {
    expect(safeAppPath("/register?ref=ABCD-EFGH&plan=family&country=GB&region=eu&email=secret&next=%2Fmeasurements%3Fmetric%3Dglucose%26token%3Dproof#proof", origin, "region"))
      .toBe("/register?region=eu&plan=family&ref=ABCD-EFGH&country=GB&next=%2Fmeasurements%3Fmetric%3Dglucose");
    expect(safeAppPath("/login?next=%2Flogin%3Fnext%3D%2Fpeople", origin, "region")).toBe("/login?next=%2F");
    expect(safeAppPath("/login?next=/people&next=/calendar", origin, "region")).toBe("/login");
    expect(safeAppPath("/login?next=/", origin, "region")).toBe("/login?next=%2F");
    expect(safeAppPath("/register?region=mars&plan=business&ref=bad%20value&country=ZZ", origin, "region")).toBe("/register");
    expect(safeAppPath("/register?country=gb&plan=family&plan=family", origin, "region")).toBe("/register");
  });
});

it("classifies the live protected routes and their actual flag nesting", () => {
  // Route declarations, rather than an independent registry copy, drive this drift gate.
  const declarations = [...appSource.matchAll(/<Route\s+path="([^"]+)"\s+element=\{([\s\S]*?)\}\s*\/>/g)];
  expect(declarations.length).toBeGreaterThan(70);
  for (const [, pattern, body] of declarations) {
    if (!body.includes("ProtectedRoute") && pattern.startsWith("/")) continue; // Public ceremony.
    if (pattern === "*") continue; // Catch-all, never a destination.
    if (pattern === "integrations/callback") { // OAuth code/state, never a return.
      expect(registeredReturnRoute("/integrations/callback")).toBeNull();
      continue;
    }
    if (pattern === "/claim-family") { // A one-time claim link, lost by a sign-in anyway.
      expect(registeredReturnRoute("/claim-family")).toBeNull();
      continue;
    }
    const path = "/" + pattern.replace(/^\//, "").replace(/:[A-Za-z]+\??/g, "member-a");
    const route = registeredReturnRoute(path);
    expect(route, pattern).not.toBeNull();
    const flags = [...body.matchAll(/<RequireFlag flag="([^"]+)"/g)].map(m => m[1]);
    if (body.includes("CyclePageRoute")) {
      // Cycle's own gate is `cycle`; its legacy `?view=intimacy` redirects to the Intimacy page.
      expect(cycleSource).toMatch(/<RequireFlag flag="cycle">/);
      expect(cycleSource).toMatch(/search.get\("view"\) === "intimacy"/);
      expect(route?.flags).toEqual(["cycle"]);
      expect(registeredReturnRoute(path + "?view=intimacy")?.flags).toEqual(["intimacy_log"]);
      expect(registeredReturnRoute("/intimacy")?.flags).toEqual(["intimacy_log"]);
      expect(registeredReturnRoute("/intimacy/member-a")?.flags).toEqual(["intimacy_log"]);
      expect(safeAppPath("/intimacy/member-a", origin)).toBe("/intimacy/member-a");
    } else expect(route?.flags, pattern).toEqual(flags);
    expect(route?.writeOnly, pattern).toBe(pattern === "log/:eventId" || pattern === "documents/extract");
  }
  expect(registeredReturnRoute("/measurements/table")?.memberId).toBeNull();
  expect(registeredReturnRoute("/measurements/member-a")?.memberId).toBe("member-a");
  expect(registeredReturnRoute("/calendar/event-a?member=member-a")?.memberId).toBe("member-a");
  expect(registeredReturnRoute("/people/member-a")?.memberId).toBe("member-a");
  expect(registeredReturnRoute("/documents/doc-a")?.memberId).toBeNull();
  expect(registeredReturnRoute("/hubs/print")?.flags).toEqual(["condition_hubs"]);
  expect(registeredReturnRoute("/hubs/print/print")?.flags).toEqual(["condition_hubs", "reports"]);
});

it.each(["/inbox", "/inbox/item-1"])("keeps owned Inbox history returnable while receiving is off: %s", path => {
  expect(registeredReturnRoute(path)).toEqual({ flags: [], memberId: null, contextSubjectId: null, writeOnly: false });
  expect(safeAppPath(path, origin)).toBe(path);
});

it("returns to Plan & limits after sign-in", () => {
  expect(registeredReturnRoute("/plan")).toEqual({ flags: [], memberId: null, contextSubjectId: null, writeOnly: false });
  expect(authEntryPath("login", "/plan", origin)).toBe("/login?next=%2Fplan");
  expect(resolveReturnPath("/plan", "/", origin)).toBe("/plan");
});

it("keeps existing API key management returnable while API key creation is off", () => {
  expect(registeredReturnRoute("/developer")).toEqual({ flags: [], memberId: null, contextSubjectId: null, writeOnly: false });
  expect(safeAppPath("/developer", origin)).toBe("/developer");
});

// A relative opened from family history keeps whose history it is — the one context
// selector, on /people/{id} only, single-valued and ID-shaped.
it("carries historySubject only on a person route", () => {
  expect(registeredReturnRoute("/people/tom?historySubject=alex")).toEqual({
    flags: [], memberId: "tom", contextSubjectId: "alex", writeOnly: false,
  });
  expect(registeredReturnRoute("/people/tom")?.contextSubjectId).toBeNull();
  expect(registeredReturnRoute("/people/tom?historySubject=alex&historySubject=robin")?.contextSubjectId).toBeNull();
  expect(registeredReturnRoute("/family-history?historySubject=alex")?.contextSubjectId).toBeNull();
  expect(registeredReturnRoute("/family-history?member=alex")?.memberId).toBe("alex");
  expect(safeAppPath("/people/tom?historySubject=alex&token=secret", origin)).toBe("/people/tom?historySubject=alex");
});
