import { FeatureFlagProvider } from "@/lib/featureFlags";
import { RouteFocusProvider, RouteFocusFallback, useRouteFocus } from "@/components/RouteFocus";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { MemoryRouter, Route, Routes, useNavigate } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { toast } from "sonner";
import { api, ApiError, NetworkError } from "@/lib/api";
import type {
  DocumentCollection, DocumentMeta, FamilyHistoryEntry, HereditaryRiskItem, Measurement, MedicalRecord, Member,
} from "@/lib/types";
import { PersonPage } from "./PersonPage";
import { UnitProvider } from "@/providers/UnitProvider";
import { LeaveFamilyResultProvider } from "@/providers/LeaveFamilyResultProvider";
import { proofOf } from "@/test/passwordProof";

vi.mock("@/lib/opaqueAccount", async (original) =>
  (await import("@/test/passwordProof")).withoutExchange(await original()));

/**
 * Failed reads on the person profile. `(records.data ?? [])` typeset a failed records read as "No records
 * yet.", and `documents.data?.length ?? 0` summarised a failed documents read as "Nothing
 * uploaded yet" — negatives about a person from reads that never answered. And ANY failure of
 * the person read, a dropped connection included, was announced as "Person not found — they may
 * have been removed": only the server saying so may say that.
 */

const session = vi.hoisted(() => ({ units: [{ id: "f1", name: "Doe", role: "owner", is_personal: false }] }));
vi.mock("@/providers/AuthProvider", async original => ({ ...await original<typeof import("@/providers/AuthProvider")>(), useAuth: () => ({ user: { id: "u1", email_status: "verified", units: session.units }, refreshUser: vi.fn() }) }));
const active = vi.hoisted(() => ({ adoptMember: vi.fn(), setPageNavigator: vi.fn() }));
vi.mock("@/providers/ActiveMemberProvider", () => ({
  useActiveMember: () => active,
}));
const permissions = vi.hoisted(() => ({ role: "owner" as "owner" | "admin" | "member" | "viewer", canManage: true, canEdit: true }));
vi.mock("@/lib/roles", async (original) => ({
  ...await original<typeof import("@/lib/roles")>(),
  useUnitRole: () => permissions,
}));
vi.mock("@/lib/capabilities", () => ({ useUnitCapabilities: () => ({ soloUsers: false }) }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/components/WriteGate", () => ({
  WriteGate: ({ children }: { children: ReactNode }) => permissions.canEdit ? <>{children}</> : null,
}));
// Most leaf cards have their own read tests. Keep the newly collapsible cards real so
// section navigation also exercises their picker and mounted content.
const none = vi.hoisted(() => () => null);
vi.mock("@/components/CaregiverCard", () => ({ CaregiverCard: none }));
vi.mock("@/components/GeneticsCard", () => ({ GeneticsCard: none }));
vi.mock("@/components/TreatmentsCard", () => ({ TreatmentsCard: none }));
vi.mock("@/components/EmergencyCard", () => ({ EmergencyCard: none }));
vi.mock("@/components/GlucoseAnalyticsCard", () => ({ GlucoseAnalyticsCard: none }));
vi.mock("@/components/IntakeCard", () => ({ IntakeCard: none }));
vi.mock("@/components/EditPhotoButton", () => ({ EditPhotoButton: none }));
vi.mock("@/components/BiologicalAgeCard", () => ({ BiologicalAgeCard: none }));
vi.mock("@/components/LabResultsCard", () => ({ LabResultsCard: none }));
vi.mock("@/components/DosesCard", () => ({ DosesCard: none }));
vi.mock("@/components/AssessmentsCard", () => ({ AssessmentsCard: none }));
vi.mock("@/components/MeasurementSparklines", () => ({ MeasurementSparklines: none }));
vi.mock("@/components/MemberAvatar", () => ({ MemberAvatar: none }));
vi.mock("@/components/MoveOutDialog", () => ({ MoveOutDialog: none }));
vi.mock("@/components/NutrientsCard", () => ({ NutrientsCard: none }));
vi.mock("@/components/NutritionCard", () => ({ NutritionCard: none }));
vi.mock("@/components/ExerciseCard", () => ({ ExerciseCard: none }));
vi.mock("@/components/PersonTimeline", () => ({ PersonTimeline: none }));
vi.mock("@/components/RecordDetailDialog", () => ({ RecordDetailDialog: none }));
vi.mock("@/components/RelationshipsCard", () => ({ RelationshipsCard: none }));
vi.mock("@/components/SleepCard", () => ({ SleepCard: none }));
vi.mock("@/components/SocialHistoryCard", () => ({ SocialHistoryCard: none }));
vi.mock("@/components/CycleCard", () => ({ CycleCard: none }));
vi.mock("@/components/GraduateDialog", () => ({ GraduateDialog: none }));
vi.mock("@/components/UploadDocumentDialog", () => ({ UploadDocumentDialog: none }));

// Stands in for the real card's own empty sentence, which is what a `?? []` would reach.
vi.mock("@/components/PersonDocumentsCard", () => ({
  PersonDocumentsCard: ({
    documents,
    collections,
  }: {
    documents: DocumentMeta[];
    collections: DocumentCollection[];
  }) => <p>{documents.length + collections.length === 0 ? "No documents yet." : "Documents listed"}</p>,
}));
vi.mock("@/lib/api", async (original) => {
  const actual = await original<typeof import("@/lib/api")>();
  return {
    ...actual,
    api: {
      ...actual.api,
      featureFlags: vi.fn().mockResolvedValue({genetics: true, documents: true, family_history: true, labs: true, reports: true, assessments: true}),
      getMember: vi.fn(),
      listMembers: vi.fn(),
      listMemberships: vi.fn(),
      listReportLinks: vi.fn(),
      listRecords: vi.fn(),
      listDocuments: vi.fn(),
      listCollections: vi.fn(),
      listMeasurements: vi.fn(),
      getMeasurementIndex: vi.fn(),
      listMetricRanges: vi.fn(),
      getMeasurementsDaily: vi.fn(),
      listSupplements: vi.fn(),
      familyHistory: vi.fn(),
      hereditaryRisk: vi.fn(),
      unitUsage: vi.fn(),
      deleteMember: vi.fn(),
      getCloseAccountPreview: vi.fn(),
      leaveFamily: vi.fn(),
      twofaStatus: vi.fn(),
      getErasureRequest: vi.fn(),
    },
  };
});

const robin = {
  id: "m1",
  display_name: "Robin",
  user_id: null,
  is_self: false,
  linked_unit_name: null,
  is_deceased: false,
  has_photo: false,
} as unknown as Member;
const offline = () => Promise.reject(new NetworkError());
const never = () => new Promise<never>(() => {});

const readFailed = (subject: string) =>
  `We can't tell you about ${subject} yet — this didn't load. Nothing has been lost.`;

function PageHarness({ client, entry = "/people/m1" }: { client: QueryClient; entry?: string }) {
  return (
    <QueryClientProvider client={client}>
      <UnitProvider><FeatureFlagProvider>
        <MemoryRouter initialEntries={[entry]}><RouteFocusProvider><RouteFocusFallback /><FocusPageHeading />
          <LeaveFamilyResultProvider>
            <Routes>
              <Route path="/people/:memberId" element={<PersonPage />} />
              <Route path="/people" element={<p>People list</p>} />
              <Route path="/family-history" element={<p>Family history page</p>} />
            </Routes>
          </LeaveFamilyResultProvider>
        </RouteFocusProvider></MemoryRouter>
      </FeatureFlagProvider></UnitProvider>
    </QueryClientProvider>
  );
}
function page(
  client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } }),
  entry?: string,
) {
  return render(<PageHarness client={client} entry={entry} />);
}

beforeEach(() => {
  localStorage.removeItem("mm-active-unit");
  session.units = [{ id: "f1", name: "Doe", role: "owner", is_personal: false }];
  permissions.canManage = true;
  permissions.canEdit = true;
  permissions.role = "owner";
  vi.mocked(api.listMemberships).mockReset().mockResolvedValue([]);
  vi.mocked(api.listReportLinks).mockReset().mockResolvedValue([]);
  vi.mocked(toast.success).mockClear();
  vi.mocked(api.getMember).mockReset().mockResolvedValue(robin);
  vi.mocked(api.listMembers).mockReset().mockResolvedValue([robin]);
  active.adoptMember.mockReset();
  active.setPageNavigator.mockReset();
  vi.mocked(api.listRecords).mockReset().mockResolvedValue([]);
  vi.mocked(api.listDocuments).mockReset().mockResolvedValue([]);
  vi.mocked(api.listCollections).mockReset().mockResolvedValue([]);
  vi.mocked(api.listMeasurements).mockReset().mockResolvedValue([]);
  vi.mocked(api.getMeasurementIndex).mockReset().mockResolvedValue({ complete: true, readings: [] });
  vi.mocked(api.listMetricRanges).mockReset().mockResolvedValue([]);
  vi.mocked(api.getMeasurementsDaily).mockReset().mockResolvedValue({
    coverage: { complete: true, rebuilding: false, truncated: false, version: 1 }, days: [],
  });
  vi.mocked(api.listSupplements).mockReset().mockResolvedValue([]);
  vi.mocked(api.familyHistory).mockReset().mockResolvedValue({ entries: [] } as never);
  vi.mocked(api.hereditaryRisk).mockReset().mockResolvedValue([]);
  vi.mocked(api.unitUsage).mockReset().mockResolvedValue({} as never);
  vi.mocked(api.deleteMember).mockReset().mockResolvedValue({ request_id: "r1" });
  vi.mocked(api.getCloseAccountPreview).mockReset().mockResolvedValue({ erase: [], shared: [] });
  vi.mocked(api.leaveFamily).mockReset().mockResolvedValue({ request_id: "r1", copy_family_id: "f2", recovery_code: "quasar nimbus falcon" });
  vi.mocked(api.twofaStatus).mockReset().mockResolvedValue({ enabled: false, recovery_acknowledged: false, recovery_codes_remaining: 0, has_passkey: false });
  vi.mocked(api.getErasureRequest).mockReset().mockResolvedValue({ id: "r1", scope: "person", status: "accepted", accepted_at: "2026-10-04T12:00:00Z", completed_at: null });
});
afterEach(() => {
  cleanup();
  window.history.replaceState(null, "", window.location.pathname);
});

describe("person section disclosure", () => {
  it.each(["metric", "date range"])("keeps the chosen %s when navigating to the open Measurements card", async (choice) => {
    const recent = new Date(Date.now() - 86_400_000).toISOString();
    const readings: Measurement[] = [
      { id: "weight", member_id: "m1", metric_type: "weight", measured_at: new Date().toISOString(),
        value: 70, value2: null, unit: "kg", custom_metric: null, notes: null, source: "manual" },
      { id: "bp", member_id: "m1", metric_type: "blood_pressure", measured_at: recent,
        value: 120, value2: 80, unit: "mmHg", custom_metric: null, notes: null, source: "manual" },
    ];
    vi.mocked(api.listMeasurements).mockResolvedValue(readings);
    vi.mocked(api.getMeasurementIndex).mockResolvedValue({ complete: true, readings });
    page();
    const region = await screen.findByRole("region", { name: "Measurements" });
    const picker = await within(region).findByRole("combobox", { name: "Metric to chart" });
    expect((picker as HTMLSelectElement).value).toBe("weight");
    const user = userEvent.setup();
    await user.selectOptions(picker, "blood_pressure");
    await user.click(within(region).getByRole("tab", { name: "7D" }));
    const nav = screen.getByRole("navigation", { name: "Sections on this page" });
    await user.click(within(nav).getByRole("link", { name: "Measurements" }));
    if (choice === "metric") {
      expect((within(region).getByRole("combobox", { name: "Metric to chart" }) as HTMLSelectElement).value).toBe("blood_pressure");
    } else {
      expect(within(region).getByRole("tab", { name: "7D" }).getAttribute("aria-selected")).toBe("true");
    }
    await user.click(within(nav).getByRole("link", { name: "Measurements" }));
    expect(within(region).getByRole("combobox", { name: "Metric to chart" })).toBe(picker);
    expect(within(region).getByRole("tab", { name: "7D" }).getAttribute("aria-selected")).toBe("true");
  });

  it("keeps repeated records expanded when navigating to the open Records section", async () => {
    vi.mocked(api.listRecords).mockResolvedValue([1, 2, 3].map((i) => ({
      id: `r${i}`, member_id: "m1", title: "Physiotherapy", record_type: "visit", occurred_on: `2026-10-0${i}`,
    } as MedicalRecord)));
    page();
    const region = await screen.findByRole("region", { name: "Records" });
    const group = await within(region).findByRole("button", { name: /Physiotherapy.*Show all/ });
    const user = userEvent.setup();
    await user.click(group);
    expect(group.getAttribute("aria-expanded")).toBe("true");
    const nav = screen.getByRole("navigation", { name: "Sections on this page" });
    await user.click(within(nav).getByRole("link", { name: "Records" }));
    expect(within(region).getByRole("button", { name: /Physiotherapy.*Hide/ }).getAttribute("aria-expanded")).toBe("true");
  });

  it("names notes and procedures by their own status, with a year kept a year", async () => {
    vi.mocked(api.listRecords).mockResolvedValue([
      { id: "n1", member_id: "m1", title: "Questions for Dr Lee", record_type: "note", date_precision: "unknown",
        occurred_on: null, occurred_year: null, ended_on: null },
      { id: "p1", member_id: "m1", title: "Knee replacement", record_type: "procedure", date_precision: "year",
        occurred_on: null, occurred_year: 2015, occurred_on_approximate: true, ended_on: null, details: { outcome: "successful" } },
    ] as unknown as MedicalRecord[]);
    page();
    const region = await screen.findByRole("region", { name: "Records" });
    const note = (await within(region).findByText("Questions for Dr Lee")).closest("button")!;
    const knee = within(region).getByText("Knee replacement").closest("button")!;
    expect(note.textContent).toContain("Note");
    expect(note.textContent).toContain("Date unknown");
    expect(knee.textContent).toContain("successful");
    expect(knee.textContent).toContain("since Around 2015");
    for (const row of [note, knee]) expect(row.textContent).not.toContain("Active");
  });

  it.each([
    ["Allergies", "None recorded."],
    ["Medications", "No active medications. Add them on the Medications page."],
  ])("keeps the open %s card mounted when navigating to it", async (title, content) => {
    page();
    const region = await screen.findByRole("region", { name: title });
    const body = await within(region).findByText(content, { exact: false });
    const nav = screen.getByRole("navigation", { name: "Sections on this page" });
    await userEvent.click(within(nav).getByRole("link", { name: title }));
    expect(within(region).getByText(content, { exact: false })).toBe(body);
  });

  it.each(["Records", "Allergies", "Measurements", "Medications", "Assessments"])("lets %s collapse and opens it from the section nav", async (title) => {
    page();
    const region = await screen.findByRole("region", { name: title });
    const toggle = within(region).getByRole("button", { name: title });
    expect(toggle.getAttribute("aria-expanded")).toBe("true");
    await userEvent.click(toggle);
    expect(toggle.getAttribute("aria-expanded")).toBe("false");
    const nav = screen.getByRole("navigation", { name: "Sections on this page" });
    await userEvent.click(within(nav).getByRole("link", { name: title }));
    expect(within(region).getByRole("button", { name: title }).getAttribute("aria-expanded")).toBe("true");
    await userEvent.click(within(region).getByRole("button", { name: title }));
    await userEvent.click(within(nav).getByRole("link", { name: title }));
    expect(within(region).getByRole("button", { name: title }).getAttribute("aria-expanded")).toBe("true");
  });
});

describe("person actions", () => {
  it("shows three primary actions and one More menu, all the same button tier", async () => {
    page();
    await screen.findByRole("heading", { name: "Robin" });
    const row = screen.getByTestId("person-actions");
    // The exact accessible names, in order: three primaries then ONE menu button.
    await within(row).findByRole("button", { name: "Share with a doctor" });
    const shown = within(row).getAllByRole("button");
    expect(shown.map((b) => b.getAttribute("aria-label") ?? b.textContent?.replace(/\s+/g, " ").trim()))
      .toEqual(["Add record", "Upload document", "Share with a doctor", "More"]);
    expect(within(row).getByRole("button", { name: "Add record" })).toBeTruthy();
    expect(within(row).getByRole("button", { name: "Upload document" })).toBeTruthy();
    // One size tier: the sm size tokens, identical on every control.
    const sized = (b: HTMLElement) => b.className.split(/\s+/).filter((c) => /^(h|px|py|size|text)-/.test(c)).sort().join(" ");
    expect(new Set(shown.map(sized)).size).toBe(1);
    expect(sized(shown[0])).toContain("px-3.5");
    // The class tokens that implement the phone breakpoint: the trailing words of each primary label
    // are visually hidden below `sm`. Three controls were measured on one 320px row; the fourth
    // ("Share with a doctor") is re-measured by the browser evidence (the row may wrap).
    for (const b of shown.slice(0, 3)) expect(b.querySelector(".max-sm\\:sr-only")).not.toBeNull();
    // jsdom has no layout or media queries, so this test CANNOT prove the row fits at 320px; that was
    // measured in headless Chromium (see the commit message).
    const user = userEvent.setup();
    await user.click(within(row).getByRole("button", { name: "More" }));
    const items = screen.getAllByRole("menuitem").map((i) => i.textContent?.trim());
    for (const name of ["Emergency card", "Edit details", "Give login access"]) {
      expect(items).toContain(name);
    }
    // The doctor flow is the primary action; More holds no duplicate.
    expect(items.some((i) => /physician|doctor/i.test(i ?? ""))).toBe(false);
    // Nothing beyond the two primaries and More is a header button.
    expect(screen.queryByRole("button", { name: "Give login access" })).toBeNull();
  });

  it.each([
    ["Edit details", "Edit details"],
    ["Give login access", "Give Robin login access"],
  ])("opens %s from More and keeps it off the header", async (action, title) => {
    page();
    await screen.findByRole("heading", { name: "Robin" });
    expect(screen.queryByRole("button", { name: action })).toBeNull();
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "More" }));
    await user.click(screen.getByRole("menuitem", { name: action }));
    expect(await screen.findByRole("dialog", { name: title })).toBeTruthy();
    expect(screen.queryByRole("menu")).toBeNull();
  });

  it.each([
    ["Edit details", "Edit details", false],
    ["Give login access", "Give Robin login access", false],
    ["Leave family…", "Leave Doe?", false],
    ["Remove person", "Remove Robin?", false],
    ["Remove person", "Robin is shared from a connected account", true],
  ])("returns focus to More after dismissing %s (%s) by keyboard", async (action, title, linked) => {
    if (action === "Leave family…") {
      vi.mocked(api.getMember).mockResolvedValue({ ...robin, user_id: "u1", is_self: true });
      vi.mocked(api.unitUsage).mockResolvedValue({ users_used: 2 } as never);
      vi.mocked(api.getCloseAccountPreview).mockResolvedValue({ erase: [], shared: [{ family_id: "f1", name: "Doe", is_last_owner: false, left_without_owner: false, candidates: [] }] });
    }
    if (linked) vi.mocked(api.getMember).mockResolvedValue({ ...robin, linked_unit_name: "Smith" });
    page();
    const more = await screen.findByRole("button", { name: "More" });
    const user = userEvent.setup();
    act(() => more.focus());
    await user.keyboard("{Enter}");
    const item = await screen.findByRole("menuitem", { name: action });
    act(() => item.focus());
    await user.keyboard("{Enter}");
    await screen.findByRole("dialog", { name: title });
    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    await waitFor(() => expect(document.activeElement).toBe(more));
  });

  it("opens the doctor flow for this person from its primary action and returns focus to it", async () => {
    vi.mocked(api.listMembers).mockResolvedValue([robin]);
    page();
    const entry = await screen.findByRole("button", { name: "Share with a doctor" });
    const user = userEvent.setup();
    await user.click(entry);
    const dialog = await screen.findByRole("dialog", { name: "Share with a doctor" });
    expect(within(dialog).getByRole("combobox", { name: "Person" })).toHaveProperty("value", "Robin");
    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    await waitFor(() => expect(document.activeElement).toBe(entry));
  });

  it("keeps an open dialog when a live refresh would hide it, and reads the person again once it closes", async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    page(client);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Share with a doctor" }));
    await screen.findByRole("dialog", { name: "Share with a doctor" });
    // A connected family confirms a link to Robin meanwhile.
    vi.mocked(api.getMember).mockResolvedValue({ ...robin, linked_unit_name: "Smith" });
    await act(async () => client.invalidateQueries({ queryKey: ["member", "f1"] }));
    expect(screen.getByRole("dialog", { name: "Share with a doctor" })).toBeTruthy();
    await user.keyboard("{Escape}");
    expect(await screen.findByText("Shared from Smith")).toBeTruthy();
  });

  it("keeps a dialog that opened while the person was being read again", async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    page(client);
    const user = userEvent.setup();
    const share = await screen.findByRole("button", { name: "Share with a doctor" });
    let answer: (member: Member) => void = () => {};
    vi.mocked(api.getMember).mockReturnValueOnce(new Promise((resolve) => { answer = resolve; }))
      .mockResolvedValue({ ...robin, linked_unit_name: "Smith" });
    act(() => void client.invalidateQueries({ queryKey: ["member", "f1"] }));
    await user.click(share);
    const dialog = await screen.findByRole("dialog", { name: "Share with a doctor" });
    await act(async () => answer({ ...robin, linked_unit_name: "Smith" }));
    expect(screen.getByRole("dialog", { name: "Share with a doctor" })).toBe(dialog);
    await user.keyboard("{Escape}");
    expect(await screen.findByText("Shared from Smith")).toBeTruthy();
  });

  it("keeps a record being added when the person becomes linked meanwhile", async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    page(client);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Add record" }));
    const dialog = await screen.findByRole("dialog");
    vi.mocked(api.getMember).mockResolvedValue({ ...robin, linked_unit_name: "Smith" });
    await act(async () => client.invalidateQueries({ queryKey: ["member", "f1"] }));
    expect(screen.getByRole("dialog")).toBe(dialog);
    await user.keyboard("{Escape}");
    expect(await screen.findByText("Shared from Smith")).toBeTruthy();
  });

  it("loads another person when Back is pressed over an open dialog", async () => {
    vi.mocked(api.getMember).mockImplementation(async (_f, id) => id === "m1" ? robin : { ...robin, id, display_name: "Sam" });
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    let go: ReturnType<typeof useNavigate> = () => {};
    const Nav = () => { go = useNavigate(); return null; };
    render(<QueryClientProvider client={client}><UnitProvider><FeatureFlagProvider><MemoryRouter initialEntries={["/people/m1"]}><RouteFocusProvider><Nav />
      <LeaveFamilyResultProvider><Routes><Route path="/people/:memberId" element={<PersonPage />} /></Routes></LeaveFamilyResultProvider>
    </RouteFocusProvider></MemoryRouter></FeatureFlagProvider></UnitProvider></QueryClientProvider>);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Share with a doctor" }));
    await screen.findByRole("dialog");
    act(() => go("/people/m2"));
    expect(await screen.findByRole("heading", { name: "Sam", hidden: true })).toBeTruthy();
  });

  it("doesn't call a person missing while their own removal is still answering", async () => {
    let answer: (accepted: { request_id: string }) => void = () => {};
    vi.mocked(api.deleteMember).mockReturnValue(new Promise((resolve) => { answer = resolve; }));
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    page(client);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "More" }));
    await user.click(screen.getByRole("menuitem", { name: "Remove person" }));
    const dialog = within(await screen.findByRole("dialog", { name: "Remove Robin?" }));
    await user.type(dialog.getByLabelText("Your password"), "password123");
    await user.click(dialog.getByRole("button", { name: "Remove person" }));
    vi.mocked(api.getMember).mockRejectedValue(new ApiError(404, "Member not found"));
    await act(async () => client.invalidateQueries({ queryKey: ["member", "f1"] }));
    expect(screen.queryByText("Person not found")).toBeNull();
    await act(async () => answer({ request_id: "r1" }));
    expect(await screen.findByText("People list")).toBeTruthy();
    expect(screen.queryByText("Person not found")).toBeNull();
  });

  // Twin: Android PersonShellParityTest.cancellingRemovePersonReturnsFocusToManageWithoutWriting;
  it("returns focus to More when Remove person is cancelled without writing", async () => {
    page();
    const more = await screen.findByRole("button", { name: "More" });
    const user = userEvent.setup();
    for (let attempt = 0; attempt < 2; attempt++) {
      await user.click(more);
      await user.click(await screen.findByRole("menuitem", { name: "Remove person" }));
      const dialog = await screen.findByRole("dialog", { name: "Remove Robin?" });
      expect(screen.queryByRole("menu")).toBeNull();
      expect(document.activeElement).not.toBe(more);
      await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
      await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
      await waitFor(() => expect(document.activeElement).toBe(more));
    }
    expect(api.deleteMember).not.toHaveBeenCalled();
  });

  it("returns focus to More when Leave family is cancelled", async () => {
    vi.mocked(api.getMember).mockResolvedValue({ ...robin, user_id: "u1", is_self: true });
    vi.mocked(api.unitUsage).mockResolvedValue({ users_used: 2 } as never);
    vi.mocked(api.getCloseAccountPreview).mockResolvedValue({ erase: [], shared: [{ family_id: "f1", name: "Doe", is_last_owner: false, left_without_owner: false, candidates: [] }] });
    page();
    const more = await screen.findByRole("button", { name: "More" });
    const user = userEvent.setup();
    await user.click(more);
    await user.click(await screen.findByRole("menuitem", { name: "Leave family…" }));
    await user.click(within(await screen.findByRole("dialog", { name: "Leave Doe?" })).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(document.activeElement).toBe(more));
    expect(api.leaveFamily).not.toHaveBeenCalled();
  });

  it("offers no writing or invite actions to a viewer", async () => {
    permissions.canManage = false;
    permissions.canEdit = false;
    permissions.role = "viewer";
    page();
    await screen.findByRole("heading", { name: "Robin" });
    await userEvent.click(screen.getByRole("button", { name: "More" }));
    expect(screen.getByRole("menuitem", { name: "Emergency card" })).toBeTruthy();
    for (const name of ["Edit details", "Give login access", "Share with physician", "Remove person", "Remove photo"]) {
      expect(screen.queryByRole("menuitem", { name })).toBeNull();
    }
    expect(screen.queryByRole("button", { name: "Upload document" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Share with a doctor" })).toBeNull();
  });
});

describe("move-out role authority", () => {
  it.each(["owner", "admin", "member", "viewer"] as const)("limits an admin's move-out action for a %s target", async (role) => {
    permissions.role = "admin";
    vi.mocked(api.getMember).mockResolvedValue({ ...robin, user_id: "u2", is_self: false });
    vi.mocked(api.listMemberships).mockResolvedValue([{ user_id: "u2", role } as never]);
    page();
    await screen.findByRole("heading", { name: robin.display_name });
    expect(screen.queryByText("Move to a separate family")).toBeNull();
  });

  it("keeps self move-out available to a viewer", async () => {
    permissions.role = "viewer";
    permissions.canManage = false;
    permissions.canEdit = false;
    vi.mocked(api.getMember).mockResolvedValue({ ...robin, user_id: "u1", is_self: true });
    page();
    expect(await screen.findByText("Move to a separate family")).toBeTruthy();
  });
});

describe("person erasure acceptance", () => {
  it.each(["copied family", "no families"])("keeps the accepted phrase and status when a session refresh switches to %s", async (remaining) => {
    vi.mocked(api.getMember).mockResolvedValue({ ...robin, user_id: "u1", is_self: true });
    vi.mocked(api.unitUsage).mockResolvedValue({ users_used: 2 } as never);
    vi.mocked(api.getCloseAccountPreview).mockResolvedValue({ erase: [], shared: [{ family_id: "f1", name: "Doe", is_last_owner: false, left_without_owner: false, candidates: [{ user_id: "u2", display_name: "Sam" }] }] });
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const view = page(client);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "More" }));
    await user.click(screen.getByRole("menuitem", { name: "Leave family…" }));
    await user.type(await screen.findByLabelText("Your password"), "password123");
    await user.click(screen.getByRole("switch", { name: "Take a copy into a new personal family" }));
    await user.click(screen.getByRole("button", { name: "Leave family" }));
    await screen.findByText("quasar");

    // The realtime /me refresh removes the departed unit; use the real UnitProvider.
    session.units = remaining === "copied family" ? [{ id: "f2", name: "My copy", role: "owner", is_personal: true }] : [];
    view.rerender(<PageHarness client={client} />);
    expect(screen.getByRole("dialog", { name: "You have left the family" })).toBeTruthy();
    for (const word of ["quasar", "nimbus", "falcon"]) expect(screen.getByText(word)).toBeTruthy();
    expect(screen.getByText("Deleting…")).toBeTruthy();
    expect(client.getQueryCache().getAll().some((q) => JSON.stringify(q.state.data)?.includes("quasar"))).toBe(false);

    await act(async () => client.setQueryData(["erasure-request", "r1"], { id: "r1", scope: "person", status: "completed", accepted_at: "2026-10-04T12:00:00Z", completed_at: "2026-10-04T12:01:00Z" }));
    expect(await screen.findByText("Deleted")).toBeTruthy();
    await user.click(screen.getByRole("checkbox"));
    await user.click(screen.getByRole("button", { name: "Done" }));
    expect(await screen.findByText("People list")).toBeTruthy();
    expect(screen.queryByText("quasar")).toBeNull();
  });

  it("keeps the one-time leave phrase when the removed profile is invalidated", async () => {
    vi.mocked(api.getMember).mockResolvedValue({ ...robin, user_id: "u1", is_self: true });
    vi.mocked(api.unitUsage).mockResolvedValue({ users_used: 2 } as never);
    vi.mocked(api.getCloseAccountPreview).mockResolvedValue({ erase: [], shared: [{ family_id: "f1", name: "Doe", is_last_owner: false, left_without_owner: false, candidates: [{ user_id: "u2", display_name: "Sam" }] }] });
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    page(client);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "More" }));
    await user.click(screen.getByRole("menuitem", { name: "Leave family…" }));
    await user.type(await screen.findByLabelText("Your password"), "password123");
    await user.click(screen.getByRole("button", { name: "Leave family" }));
    await screen.findByText("quasar");
    vi.mocked(api.getMember).mockRejectedValue(new ApiError(404, "Member not found"));
    await act(async () => client.invalidateQueries({ queryKey: ["member", "f1", "m1"] }));
    expect(api.getMember).toHaveBeenCalledTimes(1);
    expect(screen.getByText("quasar")).toBeTruthy();
    expect(screen.getByText("Deleting…")).toBeTruthy();
    await user.click(screen.getByRole("checkbox"));
    await user.click(screen.getByRole("button", { name: "Done" }));
    expect(await screen.findByText("People list")).toBeTruthy();
  });

  it("removes the person from the cached list immediately on 202 without claiming deletion is completed", async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
    client.setQueryData(["members", "f1"], [robin, { ...robin, id: "m2", display_name: "Sam" }]);
    page(client);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "More" }));
    await user.click(screen.getByRole("menuitem", { name: "Remove person" }));
    const confirm = within(screen.getByRole("dialog")).getByRole("button", { name: "Remove person" }) as HTMLButtonElement;
    // The delete takes the caller's password first.
    expect(confirm.disabled).toBe(true);
    await user.type(within(screen.getByRole("dialog")).getByLabelText("Your password"), "password123");
    await user.click(confirm);
    expect(await screen.findByText("People list")).toBeTruthy();
    expect(api.deleteMember).toHaveBeenCalledWith("f1", "m1", expect.objectContaining({ password: "", ...proofOf("password123") }));
    expect(client.getQueryData<Member[]>(["members", "f1"])?.map((m) => m.id)).toEqual(["m2"]);
    expect(screen.queryByText("Person removed")).toBeNull();
    expect(screen.queryByText("Deleted")).toBeNull();
    expect(toast.success).toHaveBeenCalledWith("Deleting…");
  });

  it("offers leave on the caller's shared profile outside the write gate", async () => {
    permissions.canManage = false;
    permissions.canEdit = false;
    vi.mocked(api.getMember).mockResolvedValue({ ...robin, user_id: "u1", is_self: true });
    vi.mocked(api.unitUsage).mockResolvedValue({ users_used: 2 } as never);
    vi.mocked(api.getCloseAccountPreview).mockResolvedValue({ erase: [], shared: [{ family_id: "f1", name: "Doe", is_last_owner: false, left_without_owner: false, candidates: [{ user_id: "u2", display_name: "Sam" }] }] });
    page();
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "More" }));
    await user.click(screen.getByRole("menuitem", { name: "Leave family…" }));
    expect(await screen.findByRole("radio", { name: "Nothing stays — remove me completely" })).toBeTruthy();
  });
});

describe("PersonPage over failed reads", () => {
  it("does not say 'No records yet.' when the records read failed, and offers Try again", async () => {
    vi.mocked(api.listRecords).mockImplementation(offline);
    page();
    const records = await screen.findByRole("region", { name: "Records" });
    expect(
      await within(records).findByText(
        "We can't tell you about this person's records yet — this didn't load. Nothing has been lost.",
      ),
    ).toBeTruthy();
    expect(screen.queryByText(/No records yet/)).toBeNull();

    vi.mocked(api.listRecords).mockResolvedValue([]);
    await userEvent.click(within(records).getByRole("button", { name: "Try again" }));
    expect(await within(records).findByText(/No records yet/)).toBeTruthy();
  });

  it("does not say 'No records yet.' while the records read is still pending", async () => {
    vi.mocked(api.listRecords).mockImplementation(never);
    page();
    const records = await screen.findByRole("region", { name: "Records" });
    expect(within(records).getByText("Checking this person's records…")).toBeTruthy();
    expect(screen.queryByText(/No records yet/)).toBeNull();
  });

  it("does not summarise a failed documents read as 'Nothing uploaded yet'", async () => {
    vi.mocked(api.listDocuments).mockImplementation(offline);
    page();
    const docs = await screen.findByRole("region", { name: "Documents" });
    await within(docs).findByText(/Didn't load/);
    expect(within(docs).queryByText(/Nothing uploaded yet/)).toBeNull();

    // Opened, the section says what failed rather than the card's "No documents yet."
    await userEvent.click(within(docs).getAllByRole("button")[0]);
    expect(
      await within(docs).findByText(
        "We can't tell you about this person's documents yet — this didn't load. Nothing has been lost.",
      ),
    ).toBeTruthy();
    expect(within(docs).queryByText("No documents yet.")).toBeNull();
  });

  it("still summarises landed, empty documents as 'Nothing uploaded yet'", async () => {
    page();
    const docs = await screen.findByRole("region", { name: "Documents" });
    expect(await within(docs).findByText("Nothing uploaded yet")).toBeTruthy();
  });

  it("does not call a person 'not found' when their read never reached the server", async () => {
    vi.mocked(api.getMember).mockImplementation(offline);
    page();
    expect(
      await screen.findByText(
        "We can't tell you about this person yet — this didn't load. Nothing has been lost.",
      ),
    ).toBeTruthy();
    expect(screen.queryByText("Person not found")).toBeNull();

    vi.mocked(api.getMember).mockResolvedValue(robin);
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByRole("heading", { level: 1, name: "Robin" })).toBeTruthy();
  });

  it("says 'Person not found' when the server says so", async () => {
    vi.mocked(api.getMember).mockRejectedValue(new ApiError(404, "Member not found"));
    page();
    expect(await screen.findByText("Person not found")).toBeTruthy();
  });

  // Removed (or moved out) on another device while their profile sat in the cache: the refetch
  // on return answers 404, and react-query keeps the old data beside the error. The server's
  // answer must win, or the page offers Edit / Upload / Log dose on a person who is gone.
  it("says 'Person not found' when the server says so over a cached profile", async () => {
    vi.mocked(api.getMember).mockRejectedValue(new ApiError(404, "Member not found"));
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    client.setQueryData(["member", "f1", "m1"], robin);
    page(client);
    expect(await screen.findByText("Person not found")).toBeTruthy();
    expect(screen.queryByRole("heading", { level: 1, name: "Robin" })).toBeNull();
  });

  it("keeps a cached profile when only the connection failed", async () => {
    vi.mocked(api.getMember).mockImplementation(offline);
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    client.setQueryData(["member", "f1", "m1"], robin);
    page(client);
    await waitFor(() => expect(api.getMember).toHaveBeenCalled());
    await waitFor(() =>
      expect(client.getQueryState(["member", "f1", "m1"])?.status).toBe("error"),
    );
    expect(screen.getByRole("heading", { level: 1, name: "Robin" })).toBeTruthy();
    expect(screen.queryByText("Person not found")).toBeNull();
  });

  it("does not summarise documents as 'Nothing uploaded yet' while they are still loading", async () => {
    vi.mocked(api.listDocuments).mockImplementation(never);
    page();
    const docs = await screen.findByRole("region", { name: "Documents" });
    expect(await within(docs).findByText("Checking…")).toBeTruthy();
    expect(within(docs).queryByText(/Nothing uploaded yet/)).toBeNull();
  });

  it("says the hereditary risk didn't load instead of dropping the section", async () => {
    vi.mocked(api.hereditaryRisk).mockImplementation(offline);
    page();
    const risk = await screen.findByRole("region", { name: "Hereditary risk" });
    expect(await within(risk).findByText(readFailed("this person's hereditary risk"))).toBeTruthy();

    vi.mocked(api.hereditaryRisk).mockResolvedValue([
      {
        title: "Lynch syndrome",
        relative_id: "m2",
        relative_name: "Sam",
        relation: "Father",
        degree: 1,
        inheritance_pattern: null,
        occurred_on: null,
      },
    ]);
    await userEvent.click(within(risk).getByRole("button", { name: "Try again" }));
    expect(await within(risk).findByText("Lynch syndrome")).toBeTruthy();
  });

  it("says what relatives shared didn't load instead of dropping the section", async () => {
    vi.mocked(api.familyHistory).mockImplementation(offline);
    page();
    const section = await screen.findByRole("region", { name: "Hereditary conditions" });
    expect(
      await within(section).findByText(readFailed("this person's shared hereditary conditions")),
    ).toBeTruthy();
    expect(within(section).queryByText("None recorded.")).toBeNull();

    vi.mocked(api.familyHistory).mockResolvedValue({
      entries: [
        {
          shared_id: "s1",
          linked_member_id: "m1",
          title: "Haemochromatosis",
          body: null,
          occurred_on: null,
          inheritance_pattern: null,
          owner_family_name: "Smith",
          shared_at: "2026-01-01T00:00:00Z",
        },
      ],
    } as never);
    await userEvent.click(within(section).getByRole("button", { name: "Try again" }));
    expect(await within(section).findByText("Haemochromatosis")).toBeTruthy();
  });
});

import {setUserTimeZone} from "@/lib/utils";
it("resolves the person measurement card in the account zone", async () => {
  setUserTimeZone("Asia/Kathmandu");
  try {
    vi.mocked(api.listMeasurements).mockResolvedValue([{id: "weight", member_id: "m1", metric_type: "weight", measured_at: new Date().toISOString(), value: 70, value2: null, unit: "kg", custom_metric: null, notes: null, source: "manual"}]);
    page();
    await screen.findByRole("region", {name: "Measurements"});
    await waitFor(() => expect(vi.mocked(api.listMeasurements).mock.calls.some(([,p]) => p?.tz === "Asia/Kathmandu" && p.start?.endsWith("T18:15:00.000Z") && p.end?.endsWith("T18:15:00.000Z"))).toBe(true));
  } finally {setUserTimeZone(undefined);}
});

it("opens the canonical claim permission dialog from the person action", async () => {
  const user = userEvent.setup();
  vi.mocked(api.listMemberships).mockResolvedValue([{ user_id: "u2", display_name: "Alex", email: "alex@example.test", role: "member", email_status: "verified", pending_role: null, member_id: null, is_self: false }]);
  page();
  await screen.findByText("Robin");
  await user.click(screen.getByRole("button", { name: "More" }));
  await user.click(await screen.findByRole("menuitem", { name: "Allow a login to claim this person" }));
  expect(await screen.findByRole("dialog", { name: "Allow a login to claim this person" })).toBeTruthy();
  expect(await screen.findByRole("option", { name: /Alex/ })).toBeTruthy();
});

it("hides another login's delete and move-out but preserves non-root self departure", async () => {
  vi.mocked(api.getMember).mockResolvedValue({ ...robin, user_id: "u2", is_self: false });
  const user = userEvent.setup();
  page();
  await screen.findByText("Robin");
  await user.click(screen.getByRole("button", { name: "More" }));
  expect(screen.queryByRole("menuitem", { name: "Remove person" })).toBeNull();
  expect(screen.queryByText(/Move.*own family/)).toBeNull();
});


it.each(["member", "viewer"] as const)("offers no claim permission action to a %s", async (role) => {
  permissions.role = role; permissions.canManage = false; permissions.canEdit = role === "member";
  const user = userEvent.setup(); page(); await screen.findByText("Robin");
  await user.click(screen.getByRole("button", { name: "More" }));
  expect(screen.queryByRole("menuitem", { name: "Allow a login to claim this person" })).toBeNull();
});

it("maps a stale delete refusal by code without displaying the server text", async () => {
  const copy = "This person has their own login. They can leave this family from Settings → Families and choose what stays.";
  vi.mocked(api.deleteMember).mockRejectedValue(new ApiError(409, "raw server message", { code: "person_has_login" }));
  const user = userEvent.setup(); page(); await screen.findByText("Robin");
  await user.click(screen.getByRole("button", { name: "More" }));
  await user.click(await screen.findByRole("menuitem", { name: "Remove person" }));
  await user.type(await screen.findByLabelText("Your password"), "password123");
  await user.click(await screen.findByRole("button", { name: "Remove person" }));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith(copy));
});

it("keeps a wrong delete password inline in the confirm", async () => {
  vi.mocked(api.deleteMember).mockRejectedValue(new ApiError(400, "current password is incorrect"));
  const user = userEvent.setup(); page(); await screen.findByText("Robin");
  await user.click(screen.getByRole("button", { name: "More" }));
  await user.click(await screen.findByRole("menuitem", { name: "Remove person" }));
  expect(screen.getByText("Deleting a person can't be undone. Enter your password to confirm.")).toBeTruthy();
  await user.type(await screen.findByLabelText("Your password"), "wrong-password");
  await user.click(await screen.findByRole("button", { name: "Remove person" }));
  expect(await within(screen.getByRole("dialog")).findByText("That password didn't match.")).toBeTruthy();
  expect(toast.error).not.toHaveBeenCalled();
});


function FocusPageHeading() {
  const { requestHeadingFocus } = useRouteFocus();
  return <button onClick={requestHeadingFocus}>Focus page heading</button>;
}
it("registers its real h1 for route focus instead of the shell fallback", async () => {
  page();
  await waitFor(() => expect(screen.queryByRole("heading", {name: "Health record"})).toBeNull());
  const heading = screen.getByRole("heading", {level: 1});
  fireEvent.click(screen.getByRole("button", {name: "Focus page heading"}));
  await waitFor(() => expect(document.activeElement).toBe(heading));
});

// Onset rides every person-page adapter — own records, risk and shared rows.
describe("hereditary onset on the person page", () => {
  it.each([
    [42, "years", "Onset at age 42"],
    [42, "approximate", "Onset around age 42"],
    [null, "unknown", "Onset age unknown"],
  ] as const)("person adapters retain %s/%s onset", async (age, precision, expected) => {
    const onset = { onset_age_years: age, onset_age_precision: precision };
    vi.mocked(api.listRecords).mockResolvedValue([{
      id: "own-onset", member_id: "m1", record_type: "condition", title: "Own onset condition",
      is_hereditary: true, occurred_on: null, body: null, details: null, ...onset,
    } as MedicalRecord]);
    vi.mocked(api.hereditaryRisk).mockResolvedValue([{
      title: "Relative onset condition", relative_id: "m2", relative_name: "Tom",
      relation: "Father", degree: 1, inheritance_pattern: null, occurred_on: null, ...onset,
    } as HereditaryRiskItem]);
    vi.mocked(api.familyHistory).mockResolvedValue({ entries: [{
      shared_id: "share-onset", linked_member_id: "m1", owner_family_id: "other",
      source_member_id: "other-person", source_member_name: "Robin", owner_family_name: "Other family",
      record_type: "condition", title: "Shared onset condition", degree: 0,
      occurred_on: null, shared_at: "2026-10-16T10:00:00Z", ...onset,
    } as FamilyHistoryEntry] });
    page();
    const own = await screen.findByRole("region", { name: "Hereditary conditions" });
    const risk = await screen.findByRole("region", { name: "Hereditary risk" });
    await within(own).findByText("Shared onset condition");
    await waitFor(() => expect(within(own).getAllByText(new RegExp(expected))).toHaveLength(2));
    expect(await within(risk).findByText(new RegExp(expected))).toBeTruthy();
  });
});

// A relative opened from family history keeps whose history it is.
describe("contextual person page (historySubject)", () => {
  const sam = { ...robin, id: "m2", display_name: "Sam" } as Member;

  it("shows the relative with the named Back link and never adopts them globally", async () => {
    vi.mocked(api.listMembers).mockResolvedValue([robin, sam]);
    vi.mocked(api.getMember).mockResolvedValue(sam);
    page(undefined, "/people/m2?historySubject=m1");
    const back = await screen.findByRole("link", { name: "Back to Robin's family history" });
    expect(back.getAttribute("href")).toBe("/family-history?member=m1");
    expect(screen.queryByRole("link", { name: "People" })).toBeNull();
    await waitFor(() => expect(api.getMember).toHaveBeenCalledWith("f1", "m2"));
    expect(active.adoptMember).not.toHaveBeenCalled();
    expect(active.setPageNavigator).not.toHaveBeenCalled();
    await userEvent.click(back);
    expect(await screen.findByText("Family history page")).toBeTruthy();
  });

  it.each([
    ["a foreign subject", "/people/m2?historySubject=foreign"],
    ["a duplicated subject", "/people/m2?historySubject=m1&historySubject=m2"],
    ["a malformed subject", "/people/m2?historySubject=m%2F1"],
    ["a foreign relative", "/people/ghost?historySubject=m1"],
  ])("refuses %s before any profile read", async (_label, entry) => {
    vi.mocked(api.listMembers).mockResolvedValue([robin, sam]);
    page(undefined, entry);
    expect(await screen.findByText("This family history link isn't available")).toBeTruthy();
    expect(api.getMember).not.toHaveBeenCalled();
    expect(api.hereditaryRisk).not.toHaveBeenCalled();
    expect(active.adoptMember).not.toHaveBeenCalled();
  });

  it("holds the profile while the roster is loading", async () => {
    vi.mocked(api.listMembers).mockImplementation(never);
    page(undefined, "/people/m2?historySubject=m1");
    await waitFor(() => expect(api.listMembers).toHaveBeenCalled());
    expect(api.getMember).not.toHaveBeenCalled();
    expect(active.adoptMember).not.toHaveBeenCalled();
  });

  it("an ordinary profile still adopts the person and registers the header navigator", async () => {
    page();
    await screen.findByRole("link", { name: "People" });
    expect(active.adoptMember).toHaveBeenCalledWith("m1");
    expect(active.setPageNavigator).toHaveBeenCalled();
    expect(api.listMembers).not.toHaveBeenCalled();
  });
});
