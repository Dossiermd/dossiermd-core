import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it, vi } from "vitest";
vi.unmock("@/lib/api");
import { api } from "./api";
import { establishSession } from "./browserSession.apiTestSupport";

/** Every web adapter for a route the server gates on sharing proof. The contract test below
 *  fails when a gated route has neither an adapter here nor an entry in NOT_ON_WEB. `via` names
 *  the lib/outwardFlows.ts function that prepares, seals and activates: only it calls the adapter,
 *  and its own callers are the ones that must be wrapped. */
const ADAPTERS: Record<string, { route: string; via?: string; call: (stepUp: string) => Promise<unknown> }> = {
  prepareDocumentLink: { route: "post /families/{family_id}/documents/{document_id}/share-links/prepare", via: "sealDocumentLink", call: (stepUp) => api.prepareDocumentLink("f", "d", { expires_in_days: 7, password: true }, { stepUp }) },
  prepareCollectionLink: { route: "post /families/{family_id}/collections/{collection_id}/share-links/prepare", via: "sealDocumentLink", call: (stepUp) => api.prepareCollectionLink("f", "c", { expires_in_days: 7, password: true }, { stepUp }) },
  prepareReportLink: { route: "post /families/{family_id}/members/{member_id}/report-links/prepare", via: "sealReportLink", call: (stepUp) => api.prepareReportLink("f", "m", { sections: [], expires_in_days: 7 } as never, { stepUp }) },
  createIntakeLink: { route: "post /families/{family_id}/members/{member_id}/intake-links", call: (stepUp) => api.createIntakeLink("f", "m", { expires_in_days: 7 } as never, { stepUp }) },
  createReportSchedule: { route: "post /families/{family_id}/report-schedules", call: (stepUp) => api.createReportSchedule("f", {} as never, { stepUp }) },
  inviteMember: { route: "post /units/{family_id}/invitations", call: (stepUp) => api.inviteMember("f", { email: "a@b.c" }, { stepUp }) },
  createGraduationInvite: { route: "post /families/{family_id}/members/{member_id}/graduation-invite", call: (stepUp) => api.createGraduationInvite("f", "m", {} as never, { stepUp }) },
  resendInvitation: { route: "post /units/{family_id}/invitations/{invitation_id}/resend", call: (stepUp) => api.resendInvitation("f", "i", { stepUp }) },
  createConnectionCode: { route: "post /units/{family_id}/connection-code", call: (stepUp) => api.createConnectionCode("f", { stepUp }) },
  requestConnection: { route: "post /units/{family_id}/connections", call: (stepUp) => api.requestConnection("f", "code", undefined, { stepUp }) },
  acceptConnection: { route: "post /connections/{connection_id}/accept", call: (stepUp) => api.acceptConnection("c", { stepUp }) },
  createClaimGrant: { route: "post /families/{family_id}/members/{member_id}/claim-grants", call: (stepUp) => api.createClaimGrant("f", "m", {} as never, { stepUp }) },
  createBreakGlassGrant: { route: "post /families/{family_id}/break-glass-grants", call: (stepUp) => api.createBreakGlassGrant("f", {}, { stepUp }) },
  reissueBreakGlass: { route: "post /connections/{connection_id}/break-glass/{request_id}/reissue", call: (stepUp) => api.reissueBreakGlass("f", "c", "r", { stepUp }) },
  updateBreakGlassGrant: { route: "patch /families/{family_id}/break-glass-grants/{grant_id}", call: (stepUp) => api.updateBreakGlassGrant("f", "g", {}, { stepUp }) },
  updatePolicy: { route: "put /families/{family_id}/sharing-policy", call: (stepUp) => api.updatePolicy("f", { enabled: true }, { stepUp }) },
  updateReportTemplate: { route: "patch /families/{family_id}/report-templates/{template_id}", call: (stepUp) => api.updateReportTemplate("f", "t", { sections: [] }, { stepUp }) },
  createMcpToken: { route: "post /me/mcp/tokens", call: (stepUp) => api.createMcpToken({ family_id: "f", name: "n", scope: "read", expires_in: "90d" }, { stepUp }) },
  decideMcpAuthorization: { route: "post /me/mcp/authorize/{handle}", call: (stepUp) => api.decideMcpAuthorization("h", { family_id: "f", scope: "read", approve: true }, { stepUp }) },
};

/** Adapters with no web caller yet, and why. A caller added later leaves this list and is wrapped. */
// `updateBreakGlassGrant` is called now: a grant's Review form sends its settings, keys and
// approval in one PATCH (ADR-0061), inside `withSharingAuth`.
const UNCALLED: Record<string, string> = {};

/** Second, unwrapped adapters of a gated route, and why the server needs no proof from them.
 *  Each is pinned below to the one body that makes it proof-free. */
const UNWRAPPED_SAME_ROUTE: Record<string, { route: string; reason: string; call: () => Promise<unknown>; body: unknown }> = {
  denyMcpAuthorization: {
    route: "post /me/mcp/authorize/{handle}",
    reason: "approve:false only; the server checks sharing proof on approve, and a deny shares nothing",
    call: () => api.denyMcpAuthorization("h", "f"),
    body: { family_id: "f", scope: "read", approve: false },
  },
  setBreakGlassGrantKeys: {
    route: "patch /families/{family_id}/break-glass-grants/{grant_id}",
    reason: "emergency_keys only; a new key epoch for the same terms widens nothing (ADR-0061)",
    call: () => api.setBreakGlassGrantKeys("f", "g", { epoch: 1, wrapped_share_a: "a", wrapped_share_b: "b", wrapped_emergency_key: "k", approval: "p" }),
    body: { emergency_keys: { epoch: 1, wrapped_share_a: "a", wrapped_share_b: "b", wrapped_emergency_key: "k", approval: "p" } },
  },
};

/** The server gates these too; web has nothing to wrap, and the reason says why. */
const NOT_ON_WEB: Record<string, string> = {
  "patch /families/{family_id}/report-schedules/{schedule_id}": "gated only when recipient_email changes; every web caller sends { active } alone",
};

const contract = JSON.parse(readFileSync(join(process.cwd(), "../openapi.json"), "utf8")) as {
  paths: Record<string, Record<string, { responses?: Record<string, { description?: string }> }>>;
};
const gatedRoutes = Object.entries(contract.paths).flatMap(([path, methods]) => Object.entries(methods)
  .filter(([, operation]) => operation.responses?.["428"]?.description?.includes("sharing proof"))
  .map(([method]) => `${method} ${path}`));

function sourceFiles(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const file = join(dir, entry.name);
    if (entry.isDirectory()) return entry.name === "test" ? [] : sourceFiles(file);
    return /\.tsx?$/.test(entry.name) && !/\.(test|stories|gen)\./.test(entry.name) ? [file] : [];
  });
}

/** The index of the `)` closing the `(` at `open`. */
function closingParen(source: string, open: number): number {
  let depth = 0;
  for (let i = open; i < source.length; i++) {
    if (source[i] === "(") depth++;
    else if (source[i] === ")" && --depth === 0) return i;
  }
  return source.length;
}

/** Character ranges inside `withSharingAuth(…)` argument lists. */
function wrappedRanges(source: string): [number, number][] {
  return [...source.matchAll(/\bwithSharingAuth\(/g)].map((match) =>
    [match.index, closingParen(source, match.index + match[0].length - 1)]);
}

describe("sharing proof inventory", () => {
  it("names every gated route in the contract, and nothing the contract doesn't gate", () => {
    expect(gatedRoutes.length).toBeGreaterThan(0);
    const known = [...Object.values(ADAPTERS).map((adapter) => adapter.route), ...Object.keys(NOT_ON_WEB)];
    expect([...known].sort()).toEqual([...gatedRoutes].sort());
  });

  const sources = sourceFiles("src").filter((file) => !file.endsWith("lib/api.ts"))
    .map((file) => [file, readFileSync(file, "utf8")] as const);

  it.each(Object.keys(ADAPTERS))("%s is only ever called through withSharingAuth, passing its receipt", (adapter) => {
    const { via } = ADAPTERS[adapter];
    const direct = `(?<!typeof )\\bapi\\.${adapter}\\b`;
    if (via) {
      const callers = sources.filter(([, source]) => new RegExp(direct).test(source)).map(([file]) => file);
      expect(callers).toEqual([join("src", "lib", "outwardFlows.ts")]);
    }
    const pattern = new RegExp(via ? `(?<!function )\\b${via}(?=\\()` : direct, "g");
    const calls = sources.flatMap(([file, source]) => {
      const ranges = wrappedRanges(source);
      return [...source.matchAll(pattern)].map((match) => {
        const open = match.index + match[0].length; // a bare reference has no argument list
        return {
          file,
          wrapped: ranges.some(([a, b]) => match.index > a && match.index < b),
          // The helper's callback names its receipt `stepUp`; a call that drops it sends none.
          sendsReceipt: source[open] === "(" && /\bstepUp\b/.test(source.slice(open, closingParen(source, open))),
        };
      });
    });
    if (adapter in UNCALLED) expect(calls).toEqual([]);
    else expect(calls.length).toBeGreaterThan(0);
    expect(calls.filter((call) => !call.wrapped || !call.sendsReceipt)).toEqual([]);
  });

  it("no web caller sends a recipient change the wrapper would have to cover", () => {
    const calls = sources.flatMap(([, source]) => [...source.matchAll(/api\.updateReportSchedule\([^)]*\)/g)].map((match) => match[0]));
    expect(calls.length).toBeGreaterThan(0);
    expect(calls.filter((call) => call.includes("recipient_email"))).toEqual([]);
  });

  it.each(Object.entries(UNWRAPPED_SAME_ROUTE))("%s is a deliberate proof-free twin of a wrapped route", async (name, twin) => {
    expect(Object.values(ADAPTERS).map((adapter) => adapter.route)).toContain(twin.route);
    expect(name in ADAPTERS).toBe(false);
    await establishSession({ access_token: "access", token_type: "bearer" });
    const fetchMock = vi.fn(async () => new Response("{}", { status: 200, headers: { "Content-Type": "application/json" } }));
    vi.stubGlobal("fetch", fetchMock);
    await twin.call();
    const init = (fetchMock.mock.calls[0] as unknown as [unknown, RequestInit])[1];
    expect(init.method).toBe(twin.route.split(" ")[0].toUpperCase());
    expect(JSON.parse(String(init.body))).toEqual(twin.body);
    expect(new Headers(init.headers).get("X-Step-Up-Token")).toBeNull();
    vi.unstubAllGlobals();
  });

  it.each(Object.entries(ADAPTERS))("%s sends the receipt as X-Step-Up-Token", async (_name, adapter) => {
    await establishSession({ access_token: "access", token_type: "bearer" });
    const fetchMock = vi.fn(async () => new Response("{}", { status: 200, headers: { "Content-Type": "application/json" } }));
    vi.stubGlobal("fetch", fetchMock);
    await adapter.call("receipt");
    const init = (fetchMock.mock.calls[0] as unknown as [unknown, RequestInit])[1];
    expect(new Headers(init.headers).get("X-Step-Up-Token")).toBe("receipt");
    vi.unstubAllGlobals();
  });
});
