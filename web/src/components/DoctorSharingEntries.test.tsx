// The ONE "Share with a doctor" flow from all three entries (Reports, Sharing,
// the person page), through the REAL pages, ReportShareDialog and ReportReview. Reads are spied
// with fixed answers; the review POST and every write go through the real request()/fetch, so
// the request-absence assertions observe actual traffic. Plus the doctor_sharing_v1 copy gate.
import { vi } from "vitest";
vi.unmock("@/lib/api");
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn() } }));
// Creating a link seals the report on this device; lib/outwardFlows has its own suite.
const seal = vi.hoisted(() => ({ link: vi.fn() }));
vi.mock("@/lib/outwardFlows", async (original) => ({
  ...(await original<typeof import("@/lib/outwardFlows")>()),
  sealReportLink: seal.link,
}));
const active = vi.hoisted(() => ({ adoptMember: vi.fn(), setPageNavigator: vi.fn() }));
vi.mock("@/providers/ActiveMemberProvider", () => ({ useActiveMember: () => active }));
vi.mock("@/lib/capabilities", () => ({ useUnitCapabilities: () => ({ soloUsers: false, soloMembers: false }) }));
// The person page's leaf cards have their own suites; the share flow is what is under test.
const none = vi.hoisted(() => () => null);
for (const name of [
  "CaregiverCard", "GeneticsCard", "TreatmentsCard", "EmergencyCard", "GlucoseAnalyticsCard", "IntakeCard",
  "EditPhotoButton", "BiologicalAgeCard", "LabResultsCard", "DosesCard", "AssessmentsCard", "MeasurementSparklines",
  "MemberAvatar", "MoveOutDialog", "NutrientsCard", "NutritionCard", "ExerciseCard", "PersonTimeline",
  "RecordDetailDialog", "RelationshipsCard", "SleepCard", "SocialHistoryCard", "CycleCard", "GraduateDialog",
  "UploadDocumentDialog", "PersonDocumentsCard", "SharingAccessCard", "AutoSharingCard", "FamilyAccessInventory",
]) {
  vi.doMock(`@/components/${name}`, () => ({ [name]: none }));
}

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import fixture from "../../../tests/fixtures/doctor_sharing_v1.json";
import { api, clearTokens } from "@/lib/api";
import { browserReply, establishSession } from "@/lib/browserSession.apiTestSupport";
import { ACCESS_KINDS, DOCTOR_SHARING_COPY } from "@/lib/doctorSharing";
import { FeatureFlagProvider } from "@/lib/featureFlags";
import { historyPageOf } from "@/lib/historyPage";
import { readReportPrintScope } from "@/lib/reportPrint";
import { REPORT_REVIEW_COPY } from "@/lib/reportReview";
import type { Member, Unit } from "@/lib/types";
import { AuthContext } from "@/providers/AuthProvider";
import { LeaveFamilyResultProvider } from "@/providers/LeaveFamilyResultProvider";
import { UnitContext } from "@/providers/UnitProvider";

const CONDITION = "11111111-1111-4111-8111-111111111111";
const AMINA = {
  id: "mem-1", display_name: "Dr Amina 長谷川", relationship_label: null, sex: null, birth_year: null, birth_date: null,
  is_deceased: false, deceased_on: null, deceased_on_approximate: false, blood_type: null, is_self: false,
  user_id: null, has_photo: false, linked_unit_name: null,
} as Member;
const RELATIVE = {
  title: "Familial condition", relative_id: "relative-fixture", relative_name: null,
  relation: "Parent", degree: 1, inheritance_pattern: null, occurred_on: null,
};
const UNIT: Unit = { id: "family-1", name: "Example family", is_personal: false, role: "owner" };

function report(sections: string[], overrides: Record<string, unknown> = {}) {
  return {
    member_name: AMINA.display_name, generated_at: "2026-10-20T12:00:00Z", expires_at: null, sections,
    window_days: null, profile: null, records: [], measurements: [], labs: [], immunizations: [], hereditary: [],
    supplements: [], treatments: [], lifestyle: null, nutrition: [], exercise: [], sleep: null, assessments: [],
    documents: [], cycle: null, triggers: [], nutrition_note: "", measurement_summaries: [], hub: null, ...overrides,
  };
}
function jsonResp(status: number, body: unknown) {
  return {
    ok: status >= 200 && status < 300, status, statusText: "STATUS",
    headers: new Headers({ "content-type": "application/json" }),
    json: async () => browserReply(body),
  } as unknown as Response;
}

type Call = { method: string; path: string; body: Record<string, unknown> | null };
let calls: Call[];
let held: (() => void)[];
let holdLaterPreviews: boolean;
let previewOverrides: Record<string, unknown>[];
const probe = { pathname: "", search: "" };
function LocationProbe() {
  const location = useLocation();
  probe.pathname = location.pathname;
  probe.search = location.search;
  return null;
}

beforeEach(async () => {
  await establishSession({ access_token: "access", refresh_token: "refresh", token_type: "bearer" });
  calls = [];
  held = [];
  holdLaterPreviews = false;
  previewOverrides = [];
  probe.pathname = probe.search = "";
  localStorage.removeItem("mm-active-unit");
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(typeof input === "string" ? input : input instanceof URL ? input.href : input.url, "http://localhost");
    const method = (init?.method ?? "GET").toUpperCase();
    const body = typeof init?.body === "string" ? (JSON.parse(init.body) as Record<string, unknown>) : null;
    calls.push({ method, path: url.pathname, body });
    if (method === "POST" && url.pathname.endsWith("/report-preview")) {
      const n = calls.filter((c) => c.path.endsWith("/report-preview")).length;
      const payload = {
        review_token: `receipt-${n}`,
        review_expires_at: "2026-10-20T12:10:00Z",
        report: report((body?.sections as string[]) ?? [], {
          window_days: body?.window_days ?? null,
          ...(previewOverrides[n - 1] ?? {}),
        }),
      };
      if (holdLaterPreviews && n > 1) return new Promise<Response>((done) => held.push(() => done(jsonResp(200, payload))));
      return jsonResp(200, payload);
    }
    if (method === "GET" && url.pathname.endsWith("/members/mem-1/report")) return jsonResp(200, report(["records"]));
    return jsonResp(200, []);
  }));
  // Fixed read answers (spies on the REAL api object).
  vi.spyOn(api, "featureFlags").mockResolvedValue({ reports: true, documents: true, labs: true, family_history: true, measurements: true });
  vi.spyOn(api, "listMembers").mockResolvedValue([AMINA]);
  vi.spyOn(api, "getMember").mockResolvedValue(AMINA);
  vi.spyOn(api, "listReportTemplates").mockResolvedValue([]);
  vi.spyOn(api, "listReportSchedules").mockResolvedValue([]);
  vi.spyOn(api, "listReportLinks").mockResolvedValue([]);
  vi.spyOn(api, "listCareProviders").mockResolvedValue(historyPageOf([
    { id: "p1", name: "Dr Example", specialty: "General practice", email: "gp@clinic.example" },
  ]) as never);
  vi.spyOn(api, "listRecords").mockResolvedValue([
    { id: CONDITION, member_id: AMINA.id, record_type: "condition", title: "Condition A" },
    { id: "22222222-2222-4222-8222-222222222222", member_id: AMINA.id, record_type: "condition", title: "Unrelated condition" },
  ] as never);
  for (const [method, value] of [
    ["listDocuments", []], ["listCollections", []], ["listMeasurements", []], ["getMeasurementIndex", { complete: true, readings: [] }], ["listMetricRanges", []],
    ["listSupplements", []], ["hereditaryRisk", []], ["listMemberships", []],
    ["familyHistory", { entries: [] }], ["unitUsage", {}],
    ["getMeasurementsDaily", { coverage: { complete: true, rebuilding: false, truncated: false, version: 1 }, days: [] }],
  ] as const) {
    vi.spyOn(api as unknown as Record<string, () => Promise<unknown>>, method).mockResolvedValue(value);
  }
  seal.link.mockReset().mockResolvedValue({
    linkId: "l1", url: "https://app.test/report#token=tok-長谷川-long-share-link&key=k", password: "pw-once",
    expiresAt: "2026-11-03T12:00:00Z", asOf: "2026-10-20T12:00:00Z",
  });
  // Writes pass through to the real request()/fetch above.
  vi.spyOn(api, "createReportTemplate");
  vi.spyOn(api, "createReportSchedule");
});
afterEach(() => {
  cleanup();
  clearTokens();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const auth = {
  user: { id: "user-1", email_status: "verified", units: [UNIT], hidden_features: [], onboarding: {}, favorite_hubs: [], is_demo: false } as never,
  loading: false, sessionUnverified: false, login: async () => null, completeTwofa: async () => {},
  loginWithPasskey: async () => {}, logout: () => {}, refreshUser: async () => {},
};

async function mountAt(path: string) {
  const { ReportsPage } = await import("@/pages/ReportsPage");
  const { SharingPage } = await import("@/pages/SharingPage");
  const { PersonPage } = await import("@/pages/PersonPage");
  const { ReportPrintPage } = await import("@/pages/ReportPrintPage");
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity } } });
  render(
    <QueryClientProvider client={qc}>
      <AuthContext.Provider value={auth}>
        <UnitContext.Provider value={{ units: [UNIT], activeUnit: UNIT, setActiveUnitId: () => {} }}>
          <FeatureFlagProvider>
            <MemoryRouter initialEntries={[path]}>
              <LeaveFamilyResultProvider>
                <LocationProbe />
                <Routes>
                  <Route path="/reports" element={<ReportsPage />} />
                  <Route path="/sharing" element={<SharingPage />} />
                  <Route path="/people/:memberId" element={<PersonPage />} />
                  <Route path="/reports/print" element={<ReportPrintPage />} />
                </Routes>
              </LeaveFamilyResultProvider>
            </MemoryRouter>
          </FeatureFlagProvider>
        </UnitContext.Provider>
      </AuthContext.Provider>
    </QueryClientProvider>,
  );
}

const previews = () => calls.filter((c) => c.method === "POST" && c.path.endsWith("/report-preview"));
const writes = () => calls.filter((c) => c.method !== "GET" && !c.path.endsWith("/report-preview"));
function expectNoEffects(print: ReturnType<typeof vi.spyOn>) {
  expect(seal.link).not.toHaveBeenCalled();
  expect(api.createReportTemplate).not.toHaveBeenCalled();
  expect(api.createReportSchedule).not.toHaveBeenCalled();
  expect(print).not.toHaveBeenCalled();
  expect(writes()).toEqual([]);
}

/** Entry → (Sharing: choose the person) → Continue → Sections → review → Continue to delivery. */
async function walkToDelivery(entry: "/reports" | "/sharing" | "/people/mem-1", options: { chooseCondition?: boolean } = {}) {
  const user = userEvent.setup();
  const print = vi.spyOn(window, "print").mockImplementation(() => {});
  await mountAt(entry);
  const open = await screen.findByRole("button", { name: DOCTOR_SHARING_COPY.ENTRY });
  await waitFor(() => expect((open as HTMLButtonElement).disabled).toBe(false));
  await user.click(open);
  const dialog = await screen.findByRole("dialog", { name: DOCTOR_SHARING_COPY.ENTRY });
  expect(within(dialog).queryByRole("button", { name: DOCTOR_SHARING_COPY.CREATE_LINK })).toBeNull();
  expectNoEffects(print);
  const person = await within(dialog).findByRole("combobox", { name: DOCTOR_SHARING_COPY.PERSON_LABEL });
  if (entry === "/sharing") {
    // Sharing starts with NO person (never the first-person fallback).
    expect(person).toHaveProperty("value", "");
    await user.click(person);
    await user.click(await within(dialog).findByRole("option", { name: AMINA.display_name }));
  }
  expect(person).toHaveProperty("value", AMINA.display_name);
  await user.click(within(dialog).getByRole("button", { name: DOCTOR_SHARING_COPY.CONTINUE }));
  if (options.chooseCondition) await user.click(await within(dialog).findByRole("button", { name: "Condition A" }));
  await user.click(await within(dialog).findByRole("button", { name: REPORT_REVIEW_COPY.REVIEW_ACTION }));
  await within(dialog).findByRole("heading", { name: REPORT_REVIEW_COPY.REVIEW_HEADING });
  await waitFor(() => expect(previews()).toHaveLength(1));
  expect(previews()[0].path).toMatch(/\/families\/family-1\/members\/mem-1\/report-preview$/);
  // The named person stays visible; the review lists what the server returned.
  expect(within(dialog).getAllByText(AMINA.display_name).length).toBeGreaterThan(0);
  const included = previews()[0].body?.sections as string[];
  expect(included.length).toBeGreaterThan(0);
  expectNoEffects(print);
  const proceed = await within(dialog).findByRole("button", { name: DOCTOR_SHARING_COPY.CONTINUE_TO_DELIVERY });
  if (previewOverrides[0]?.hereditary) {
    expect((proceed as HTMLButtonElement).disabled).toBe(true);
    await user.click(within(dialog).getByRole("checkbox", { name: REPORT_REVIEW_COPY.HEREDITARY_ACK }));
  }
  await user.click(proceed);
  expectNoEffects(print);
  return { user, dialog, print };
}

describe("doctor_sharing_v1 copy twin", () => {
  it("keeps every copy key and access kind byte-identical to the shared fixture", () => {
    expect(DOCTOR_SHARING_COPY).toEqual(fixture.copy);
    expect(ACCESS_KINDS).toEqual(fixture.access_kinds);
  });
});

describe.each(["/reports", "/sharing", "/people/mem-1"] as const)("Share with a doctor from %s", (entry) => {
  it("creates one protected link only at the final action", async () => {
    const { user, dialog } = await walkToDelivery(entry);
    await user.click(within(dialog).getByRole("button", { name: DOCTOR_SHARING_COPY.CREATE_LINK }));
    expect(await within(dialog).findByText("Link created.")).toBeTruthy();
    expect(seal.link).toHaveBeenCalledTimes(1);
    expect(seal.link.mock.calls[0][0]).toMatchObject({
      familyId: "family-1",
      memberId: "mem-1",
      password: true,
      body: {
        sections: previews()[0].body?.sections,
        condition_ids: [],
        expires_in_days: 14,
        review_token: "receipt-1",
      },
    });
    expect(within(dialog).getByText("pw-once")).toBeTruthy();
    expect(api.createReportTemplate).not.toHaveBeenCalled();
    expect(api.createReportSchedule).not.toHaveBeenCalled();
  }, 30_000);

  it("hands the reviewed selection to the print route with no capability and no auto-print", async () => {
    holdLaterPreviews = true;
    const { user, dialog, print } = await walkToDelivery(entry);
    await user.click(within(dialog).getByRole("radio", { name: DOCTOR_SHARING_COPY.DELIVERY_PRINT }));
    await user.click(within(dialog).getByRole("button", { name: DOCTOR_SHARING_COPY.PRINT_ACTION }));
    await waitFor(() => expect(probe.pathname).toBe("/reports/print"));
    expect(readReportPrintScope(new URLSearchParams(probe.search))).toEqual({
      familyId: "family-1", memberId: "mem-1", selection: previews()[0].body,
    });
    expect(probe.search).not.toContain("receipt");
    await waitFor(() => expect(previews()).toHaveLength(2));
    expect(previews()[1].body).toEqual(previews()[0].body);
    await act(async () => held.splice(0).forEach((go) => go()));
    await screen.findByRole("heading", { name: REPORT_REVIEW_COPY.REVIEW_HEADING });
    expect(print).not.toHaveBeenCalled();
    expect(seal.link).not.toHaveBeenCalled();
    expect(writes()).toEqual([]);
  }, 30_000);
});

describe("print handoff keeps narrowed scope", () => {
  it("keeps the condition scope, and the print page asks its own acknowledgment again", async () => {
    holdLaterPreviews = true;
    previewOverrides = [
      { hereditary: [RELATIVE] },
      { hereditary: [RELATIVE], records: [{ record_type: "condition", title: "PRINT_TIME_CONTENT", is_hereditary: false, occurred_on_approximate: false }] },
    ];
    const { user, dialog, print } = await walkToDelivery("/people/mem-1", { chooseCondition: true });
    expect(previews()[0].body?.condition_ids).toEqual([CONDITION]);
    await user.click(within(dialog).getByRole("radio", { name: DOCTOR_SHARING_COPY.DELIVERY_PRINT }));
    await user.click(within(dialog).getByRole("button", { name: DOCTOR_SHARING_COPY.PRINT_ACTION }));
    await waitFor(() => expect(probe.pathname).toBe("/reports/print"));
    const scope = readReportPrintScope(new URLSearchParams(probe.search));
    expect(scope).toEqual({ familyId: "family-1", memberId: "mem-1", selection: previews()[0].body });
    expect(scope?.selection.condition_ids).toEqual([CONDITION]);
    await waitFor(() => expect(previews()).toHaveLength(2));
    await act(async () => held.splice(0).forEach((go) => go()));
    expect(await screen.findByText("PRINT_TIME_CONTENT")).toBeTruthy();
    // The earlier acknowledgment does not carry over: the new content is acknowledged here.
    const ack = screen.getByRole("checkbox", { name: REPORT_REVIEW_COPY.HEREDITARY_ACK }) as HTMLInputElement;
    expect(ack.checked).toBe(false);
    expect((screen.getByRole("button", { name: DOCTOR_SHARING_COPY.PRINT_ACTION }) as HTMLButtonElement).disabled).toBe(true);
    expect(print).not.toHaveBeenCalled();
    expect(writes()).toEqual([]);
  }, 30_000);
});
