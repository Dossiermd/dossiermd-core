// The print route never opens the print dialog by itself; one deliberate click
// prints a report this renderer shows completely, and document metadata (not rendered yet) holds it.
// A full-scope print URL re-reviews exactly its selection through the scoped preview POST
// (real request()/fetch below) and never falls back to the broader authenticated report GET.
import { vi } from "vitest";
vi.unmock("@/lib/api");
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { api, clearTokens } from "@/lib/api";
import { browserReply, establishSession } from "@/lib/browserSession.apiTestSupport";
import { DOCTOR_SHARING_COPY } from "@/lib/doctorSharing";
import { reportPrintUrl } from "@/lib/reportPrint";
import { REPORT_REVIEW_COPY } from "@/lib/reportReview";
import type { Schemas } from "@/lib/schema";
import type { Role } from "@/lib/types";
import { AuthContext } from "@/providers/AuthProvider";
import { ReportPrintPage } from "./ReportPrintPage";

const unit = vi.hoisted(() => ({ id: "family", role: "owner" as string }));
vi.mock("@/providers/UnitProvider", () => ({ useUnit: () => ({ activeUnit: { id: unit.id, role: unit.role } }) }));
// The tests stub the body; the doctor-flow sentinel tests render the real ReportView/HubShareBlock.
const view = vi.hoisted(() => ({ real: false }));
vi.mock("@/components/ReportView", async (original) => {
  const actual = await original<typeof import("@/components/ReportView")>();
  return {
    ReportView: (props: Parameters<typeof actual.ReportView>[0]) => view.real
      ? <actual.ReportView {...props} />
      : <p>{props.showPrint === false ? "report body" : "BUILT-IN PRINT"}</p>,
  };
});

beforeEach(async () => {
  await establishSession({ access_token: "access", refresh_token: "refresh", token_type: "bearer" });
});
afterEach(() => {
  cleanup();
  clearTokens();
  unit.id = "family";
  unit.role = "owner";
  view.real = false;
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function mount(report: Record<string, unknown>) {
  vi.spyOn(api, "getMemberReport").mockResolvedValue({ generated_at: "2026-11-01T12:00:00Z", documents: [], ...report } as never);
  const print = vi.spyOn(window, "print").mockImplementation(() => {});
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter initialEntries={["/reports/print?member=person&sections=records"]}><ReportPrintPage /></MemoryRouter>
    </QueryClientProvider>,
  );
  return print;
}

it("presents the review and prints only on one deliberate click", async () => {
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
  try {
    const print = mount({ records: [] });
    await vi.waitFor(() => expect(screen.getByText("report body")).toBeTruthy());
    await vi.advanceTimersByTimeAsync(2000);
    expect(print).not.toHaveBeenCalled();
    expect(screen.getByRole("heading", { name: REPORT_REVIEW_COPY.REVIEW_HEADING })).toBeTruthy();
    expect(screen.queryByText("BUILT-IN PRINT")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Print / Save PDF" }));
    expect(print).toHaveBeenCalledTimes(1);
  } finally {
    vi.useRealTimers();
  }
});

it("holds printing while document metadata cannot be shown", async () => {
  const print = mount({ documents: [{ id: "d1", filename: "scan.pdf" }] });
  await waitFor(() => expect(screen.getByText("report body")).toBeTruthy());
  const hold = screen.getByRole("status");
  expect(hold.textContent).toBe(REPORT_REVIEW_COPY.WEB_RENDERER_HOLD);
  expect(hold.getAttribute("aria-live")).toBe("polite");
  const button = screen.getByRole("button", { name: "Print / Save PDF" }) as HTMLButtonElement;
  expect(button.disabled).toBe(true);
  fireEvent.click(button);
  expect(print).not.toHaveBeenCalled();
});

// --- Full-scope print -------------------------------------------------------------
const CONDITION = "11111111-1111-4111-8111-111111111111";
const CONDITION_SCOPE = { sections: ["records"], condition_ids: [CONDITION], hub_ref: null, window_days: 30, expires_in_days: 14 } satisfies Schemas["ReportPreviewRequest"];
const HUB_SCOPE = { sections: [], condition_ids: [], hub_ref: `r:${CONDITION}:0`, window_days: null, expires_in_days: 14 } satisfies Schemas["ReportPreviewRequest"];
const ORDINARY_SCOPE = { sections: ["records"], condition_ids: [], hub_ref: null, window_days: null, expires_in_days: 14 } satisfies Schemas["ReportPreviewRequest"];

const record = (title: string) => ({
  record_type: "condition", title, body: null, details: null, ended_on: null, is_hereditary: false,
  occurred_on: null, occurred_on_approximate: false, occurred_year: null, date_precision: "unknown",
});
function fullReport(overrides: Record<string, unknown>) {
  return {
    member_name: "Dr Amina 長谷川", generated_at: "2026-10-20T12:00:00Z", expires_at: null, sections: ["records"],
    window_days: null, profile: null, records: [], measurements: [], labs: [], immunizations: [], hereditary: [],
    supplements: [], treatments: [], lifestyle: null, nutrition: [], exercise: [], sleep: null, assessments: [],
    documents: [], cycle: null, triggers: [], nutrition_note: "", measurement_summaries: [], hub: null, ...overrides,
  };
}
const HUB_WINDOW = { start: "2026-07-22T00:00:00Z", end: "2026-10-20T00:00:00Z", preset: "90d" };
const HUB_SHARE = {
  title: "Hub-only review",
  unavailable: false,
  tiles: [{ id: "t1", kind: "note", width: "half", height: "short", title: "Plan", window: null, text: "HUB_ONLY_INCLUDED" }],
  data: { window: HUB_WINDOW, tz: "UTC", generated_at: HUB_WINDOW.end, tiles: [{ tile_id: "t1", kind: "note", status: "ok", window: HUB_WINDOW }] },
};
/** The broader authenticated GET would show an unrelated condition and no hub. */
const BROAD = fullReport({ records: [record("UNRELATED_CONDITION_SENTINEL"), record("CONDITION_A_INCLUDED")] });
function scopedReport(selection: Schemas["ReportPreviewRequest"], overrides: Record<string, unknown> = {}) {
  return selection.hub_ref
    ? fullReport({ sections: [], hub: HUB_SHARE, ...overrides })
    : fullReport({ sections: selection.sections, window_days: selection.window_days ?? null,
        records: selection.condition_ids?.length ? [record("CONDITION_A_INCLUDED")] : [record("ORDINARY_RECORD")], ...overrides });
}

function jsonResp(status: number, body: unknown) {
  return {
    ok: status >= 200 && status < 300, status, statusText: "STATUS",
    headers: new Headers({ "content-type": "application/json" }),
    json: async () => browserReply(body),
  } as unknown as Response;
}

function authValue(userId: string) {
  return {
    user: { id: userId, units: [], hidden_features: [] } as never, loading: false, sessionUnverified: false,
    login: async () => null, completeTwofa: async () => {}, loginWithPasskey: async () => {}, logout: () => {},
    refreshUser: async () => {},
  };
}

function mountScopedPrint(
  selection: Schemas["ReportPreviewRequest"],
  role: "owner" | "viewer" = "owner",
  options: { previewStatus?: number; holdPreview?: boolean; overrides?: Record<string, unknown>; url?: string } = {},
) {
  view.real = true;
  unit.id = "family-1";
  unit.role = role satisfies Role;
  const bodies: unknown[] = [];
  const writes: string[] = [];
  let broad = 0;
  const held: (() => void)[] = [];
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(typeof input === "string" ? input : input instanceof URL ? input.href : input.url, "http://localhost");
    const method = (init?.method ?? "GET").toUpperCase();
    if (url.pathname.endsWith("/feature-flags")) return jsonResp(200, {});
    if (method === "POST" && url.pathname.endsWith("/members/mem-1/report-preview")) {
      const body = JSON.parse(String(init?.body));
      bodies.push(body);
      if (options.previewStatus) {
        return jsonResp(options.previewStatus, { detail: { code: "x", message: "Not available right now." } });
      }
      const payload = { review_token: `receipt-${bodies.length}`, review_expires_at: "2026-10-20T12:10:00Z", report: scopedReport(body, options.overrides) };
      if (options.holdPreview) return new Promise<Response>((done) => held.push(() => done(jsonResp(200, payload))));
      return jsonResp(200, payload);
    }
    if (method === "GET" && url.pathname.endsWith("/members/mem-1/report")) {
      broad += 1;
      return jsonResp(200, BROAD);
    }
    if (method !== "GET") writes.push(`${method} ${url.pathname}`);
    return jsonResp(200, []);
  }));
  const print = vi.spyOn(window, "print").mockImplementation(() => {});
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const app = (userId: string) => (
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[options.url ?? reportPrintUrl({ familyId: "family-1", memberId: "mem-1", selection })]}>
        <AuthContext.Provider value={authValue(userId)}>
          <ReportPrintPage />
        </AuthContext.Provider>
      </MemoryRouter>
    </QueryClientProvider>
  );
  const rendered = render(app("user-1"));
  return {
    print,
    previewBodies: () => bodies,
    broadReportGets: () => broad,
    writes: () => writes,
    release: async (index: number) => { await act(async () => held[index]?.()); },
    rerender: (userId: string) => rendered.rerender(app(userId)),
  };
}

describe("full-scope print", () => {
  it.each([CONDITION_SCOPE, HUB_SCOPE] satisfies Schemas["ReportPreviewRequest"][])("prints only the scoped output: %j", async (selection) => {
    const user = userEvent.setup();
    const flow = mountScopedPrint(selection);
    await screen.findByRole("heading", { name: "Review what your doctor will see" });
    await waitFor(() => expect(flow.previewBodies()).toEqual([selection]));
    expect(flow.broadReportGets()).toBe(0);
    expect(screen.queryByText("UNRELATED_CONDITION_SENTINEL")).toBeNull();
    expect(await screen.findByText(selection.hub_ref ? "HUB_ONLY_INCLUDED" : "CONDITION_A_INCLUDED")).toBeTruthy();
    expect(flow.print).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Print / Save PDF" }));
    expect(flow.print).toHaveBeenCalledTimes(1);
    expect(flow.broadReportGets()).toBe(0);
    expect(flow.writes()).toEqual([]);
  });

  it.each([404, 409, 422, 503])("unsupportedScopedPrintNeverFallsBackToBroadGet: a %s preview", async (status) => {
    const flow = mountScopedPrint(CONDITION_SCOPE, "owner", { previewStatus: status });
    await waitFor(() => expect(flow.previewBodies()).toHaveLength(1));
    await screen.findByRole("link", { name: /Back to Reports/ });
    expect(screen.queryByText(/Assembling the report/)).toBeNull();
    expect(screen.queryByRole("button", { name: "Print / Save PDF" })).toBeNull();
    expect(flow.broadReportGets()).toBe(0);
    expect(flow.print).not.toHaveBeenCalled();
    expect(flow.writes()).toEqual([]);
    expect(screen.queryByText("UNRELATED_CONDITION_SENTINEL")).toBeNull();
    // The selection is kept (Back carries its ordinary part); nothing is retried by itself.
    expect(screen.getByRole("link", { name: /Back to Reports/ }).getAttribute("href")).toBe("/reports?member=mem-1&sections=records&window=30");
    await new Promise((r) => setTimeout(r, 20));
    expect(flow.previewBodies()).toHaveLength(1);
  });

  it.each([CONDITION_SCOPE, HUB_SCOPE] satisfies Schemas["ReportPreviewRequest"][])("unsupportedScopedPrintNeverFallsBackToBroadGet: a viewer's narrowed %j", async (selection) => {
    const flow = mountScopedPrint(selection, "viewer");
    expect(await screen.findByText(DOCTOR_SHARING_COPY.PRINT_SCOPE_UNSUPPORTED)).toBeTruthy();
    await new Promise((r) => setTimeout(r, 20));
    expect(flow.previewBodies()).toHaveLength(0);
    expect(flow.broadReportGets()).toBe(0);
    expect(flow.print).not.toHaveBeenCalled();
    expect(screen.queryByRole("button", { name: "Print / Save PDF" })).toBeNull();
  });

  it("a viewer's ordinary selection keeps the authorized read GET and its explicit print", async () => {
    const flow = mountScopedPrint(ORDINARY_SCOPE, "viewer");
    const button = await screen.findByRole("button", { name: "Print / Save PDF" });
    await waitFor(() => expect((button as HTMLButtonElement).disabled).toBe(false));
    expect(flow.broadReportGets()).toBe(1);
    expect(flow.previewBodies()).toHaveLength(0);
    expect(flow.print).not.toHaveBeenCalled();
    fireEvent.click(button);
    expect(flow.print).toHaveBeenCalledTimes(1);
  });

  const base = "/reports/print?family=family-1&member=mem-1&expires_in_days=14";
  it.each([
    ["missing ordinary sections", base],
    ["empty ordinary sections", `${base}&sections=`],
    ["an unknown section", `${base}&sections=unknown`],
    ["records mixed with a hub", `${base}&sections=records&hub_ref=hub-1`],
    ["a malformed condition", `${base}&sections=records&condition_ids=not-a-uuid`],
    ["window 6", `${base}&sections=records&window=6`],
    ["window 366", `${base}&sections=records&window=366`],
    ["window 30.5", `${base}&sections=records&window=30.5`],
    ["window NaN", `${base}&sections=records&window=NaN`],
    ["expiry 0", "/reports/print?family=family-1&member=mem-1&sections=records&expires_in_days=0"],
    ["expiry 366", "/reports/print?family=family-1&member=mem-1&sections=records&expires_in_days=366"],
    ["another family", "/reports/print?family=family-2&member=mem-1&sections=records&expires_in_days=14"],
    ["a legacy URL carrying conditions", `/reports/print?member=mem-1&sections=records&condition_ids=${CONDITION}`],
    ["a legacy URL carrying a hub", "/reports/print?member=mem-1&hub_ref=hub-1"],
  ])("holds %s without assembling or printing", async (_name, url) => {
    const flow = mountScopedPrint(ORDINARY_SCOPE, "owner", { url });
    expect(await screen.findByText(DOCTOR_SHARING_COPY.PRINT_SCOPE_UNSUPPORTED)).toBeTruthy();
    await new Promise((r) => setTimeout(r, 20));
    expect(flow.previewBodies()).toHaveLength(0);
    expect(flow.broadReportGets()).toBe(0);
    expect(flow.print).not.toHaveBeenCalled();
  });

  it("retires a late scoped preview after a session change and reviews again", async () => {
    const flow = mountScopedPrint(CONDITION_SCOPE, "owner", { holdPreview: true });
    await waitFor(() => expect(flow.previewBodies()).toHaveLength(1));
    flow.rerender("user-2");
    await waitFor(() => expect(flow.previewBodies()).toHaveLength(2));
    await flow.release(0);
    expect(screen.queryByText("CONDITION_A_INCLUDED")).toBeNull();
    expect(screen.queryByRole("button", { name: "Print / Save PDF" })).toBeNull();
    await flow.release(1);
    expect(await screen.findByText("CONDITION_A_INCLUDED")).toBeTruthy();
    expect(flow.print).not.toHaveBeenCalled();
    expect(flow.broadReportGets()).toBe(0);
  });

  it("retires a late scoped preview after a family change", async () => {
    const flow = mountScopedPrint(CONDITION_SCOPE, "owner", { holdPreview: true });
    await waitFor(() => expect(flow.previewBodies()).toHaveLength(1));
    unit.id = "family-2";
    flow.rerender("user-1");
    expect(await screen.findByText(DOCTOR_SHARING_COPY.PRINT_SCOPE_UNSUPPORTED)).toBeTruthy();
    await flow.release(0);
    expect(screen.queryByText("CONDITION_A_INCLUDED")).toBeNull();
    expect(screen.queryByRole("button", { name: "Print / Save PDF" })).toBeNull();
    expect(flow.print).not.toHaveBeenCalled();
    expect(flow.previewBodies()).toHaveLength(1);
  });

  it("holds a scoped print whose documents this renderer cannot show", async () => {
    const flow = mountScopedPrint(CONDITION_SCOPE, "owner", {
      overrides: { sections: ["records", "documents"], documents: [{ id: "d1", filename: "scan.pdf", document_type: "lab_report", uploaded_at: "2026-10-20T00:00:00Z" }] },
    });
    expect(await screen.findByText(REPORT_REVIEW_COPY.WEB_RENDERER_HOLD)).toBeTruthy();
    const button = screen.getByRole("button", { name: "Print / Save PDF" }) as HTMLButtonElement;
    expect(button.disabled).toBe(true);
    fireEvent.click(button);
    expect(flow.print).not.toHaveBeenCalled();
  });

  it("asks its own relatives acknowledgment before printing", async () => {
    const user = userEvent.setup();
    const flow = mountScopedPrint(CONDITION_SCOPE, "owner", {
      overrides: { hereditary: [{ title: "Familial condition", relative_id: "relative-fixture", relative_name: null, relation: "Parent", degree: 1, inheritance_pattern: null, occurred_on: null }] },
    });
    const ack = await screen.findByRole("checkbox", { name: REPORT_REVIEW_COPY.HEREDITARY_ACK });
    const button = screen.getByRole("button", { name: "Print / Save PDF" }) as HTMLButtonElement;
    expect(button.disabled).toBe(true);
    await user.click(ack);
    expect(button.disabled).toBe(false);
    await user.click(button);
    expect(flow.print).toHaveBeenCalledTimes(1);
  });
});
