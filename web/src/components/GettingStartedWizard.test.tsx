import { ResolvedFlagFixture } from "@/test/ResolvedFlagFixture";
import { onlineManager, QueryClient, QueryClientProvider, QueryObserver } from "@tanstack/react-query";
import { useState, type ReactNode } from "react";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { toast } from "sonner";
import { afterEach, beforeEach, describe, expect, it, vi, type Mock } from "vitest";
import { VALID_DECIMAL_FORMS, INVALID_DECIMAL_FORMS } from "@/test/decimalForms";
import { api as mockedApi, ApiError, sessionEpoch } from "@/lib/api";
import { MemoryRouter } from "react-router-dom";
import { indexBounds } from "@/lib/measurementBounds";
import { handleFamilyEvent, setRealtimeStreamLive } from "@/lib/realtime";
import type { Member, MetricBounds } from "@/lib/types";
import { RouteFocusFallback, RouteFocusProvider } from "./RouteFocus";
import { GettingStartedWizard, MeasurementForm, MemberForm, OnboardingProvider } from "./GettingStartedWizard";
import { RESUME_KEY, RESUME_MAX_AGE_MS, saveResume } from "@/lib/onboardingResume";
import type { RecapItem } from "@/lib/onboardingRecap";

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date("2026-10-19T08:05:00Z"));
});

const api = vi.hoisted(() => ({
  createMember: vi.fn(),
  createRelationship: vi.fn(),
  createRecord: vi.fn(),
  createMeasurement: vi.fn(),
  uploadDocument: vi.fn(),
  conditionCatalog: vi.fn(),
  searchSupplementCatalog: vi.fn(),
  addSupplement: vi.fn(),
}));
const self = { id: "self-1", display_name: "Jamie", is_self: true } as Member;

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  api: {
    ...api,
    listMembers: vi.fn(async () => [self]),
    listRecords: vi.fn(async () => []),
    listMeasurements: vi.fn(async () => []),
    listSupplements: vi.fn(async () => []),
    listDocuments: vi.fn(async () => []),
    listCollections: vi.fn(async () => []),
    listIntegrations: vi.fn(async () => []),
    unitUsage: vi.fn(async () => ({
      nutrition_units: "metric",
      upload_limits: { file_bytes: 1024 * 1024, total_bytes: 1024 * 1024, files: 200 },
    })),
    updateProfile: vi.fn(async () => ({})),
  },
}));

// The measurement step reads the account country (glucose unit) and the shared plausibility
// bounds — the same sources the main Log dialog uses.
const authState = vi.hoisted(() => ({ user: { country: "GB" } as Record<string, unknown>, logout: vi.fn() }));
vi.mock("@/providers/AuthProvider", async original => ({
  ...await original<typeof import("@/providers/AuthProvider")>(),
  useAuth: () => ({
    user: { id: "u1", unit_system: "metric", ...authState.user },
    refreshUser: vi.fn(),
    saveSettingsProfile: (patch: Parameters<typeof mockedApi.updateProfile>[0]) => mockedApi.updateProfile(patch),
    logout: authState.logout,
  }),
}));
const unitState = vi.hoisted(() => ({ role: undefined as string | undefined }));
vi.mock("@/providers/UnitProvider", async original => ({
  ...await original<typeof import("@/providers/UnitProvider")>(), useUnit: () => ({ activeUnit: { id: "f1", role: unitState.role } }) }));
const capsState = vi.hoisted(() => ({ soloMembers: false, soloUsers: false }));
vi.mock("@/lib/capabilities", () => ({
  useUnitCapabilities: () => capsState,
}));
const boundsRows = [
  { metric_type: "weight", unit: "kg", hard_min: 0.2, hard_max: 650, soft_min: 2, soft_max: 300 },
  { metric_type: "blood_glucose", unit: "mmol/L", hard_min: 0.5, hard_max: 60, soft_min: 2, soft_max: 30 },
] as MetricBounds[];
vi.mock("@/lib/useMeasurementBounds", () => ({
  useMeasurementBounds: () => indexBounds(boundsRows),
}));

beforeEach(() => {
  capsState.soloMembers = false;
  capsState.soloUsers = false;
  delete authState.user.goals;
  delete authState.user.unit_system;
  authState.logout.mockReset();
  unitState.role = undefined;
  sessionStorage.clear();
  for (const fn of Object.values(api)) fn.mockReset();
  vi.mocked(toast.error).mockClear();
  vi.mocked(mockedApi.listSupplements).mockReset().mockResolvedValue([]);
  api.conditionCatalog.mockResolvedValue({ concepts: [] });
  api.searchSupplementCatalog.mockResolvedValue({ items: [], scope: "full" as const });
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  // Own-write echo bookkeeping is module state (lib/realtime.ts) — never let it leak.
  setRealtimeStreamLive(false);
});

// ── The inline quick-adds, driven through the whole wizard ─────────────────────────────────────
//
// Idempotency keys and upload caps for the setup wizard's inline quick-adds. Each form's Save is retried after
// a lost response with the SAME key, and the document step refuses a file over the server's cap
// before sending it. The member step is ONE create (the person and their link to you, C1), so it
// carries one key.

const keysOf = (fn: Mock) =>
  fn.mock.calls.map((c) => (c[c.length - 1] as { idempotencyKey?: string } | undefined)?.idempotencyKey);
const calledTimes = (fn: Mock, n: number) => waitFor(() => expect(fn).toHaveBeenCalledTimes(n));

function renderWizard(onOpenChange: (open: boolean) => void = () => {}, flags?: Record<string, boolean>) {
  const queryClient = new QueryClient({
    defaultOptions: { mutations: { retry: false }, queries: { retry: false } },
  });
  render(
    <QueryClientProvider client={queryClient}><ResolvedFlagFixture familyId="f1" userId="u1" flags={flags}>
      <GettingStartedWizard open onOpenChange={onOpenChange} />
    </ResolvedFlagFixture></QueryClientProvider>,
  );
}
/** Open the wizard on the n-th starter step (1 = profile, 2 = member, …, 5 = document). */
async function openAtStep(n: number, onOpenChange?: (open: boolean) => void, flags?: Record<string, boolean>) {
  renderWizard(onOpenChange, flags);
  fireEvent.click(await screen.findByRole("button", { name: /get started/i }));
  for (let i = 1; i < n; i++) fireEvent.click(screen.getByRole("button", { name: /skip step/i }));
  await waitFor(() => expect(within(screen.getByRole("main")).queryByRole("button", { name: /^save$/i })).not.toBeNull());
}
const save = () => fireEvent.click(within(screen.getByRole("main")).getByRole("button", { name: /^save( anyway)?$/i }));
const back = () => fireEvent.click(within(screen.getByRole("main")).getByRole("button", { name: /back/i }));

/** Save failed once, then saved: both attempts carry one well-formed key. */
function expectSameKey(fn: Mock) {
  const [first, retry] = keysOf(fn);
  expect(first).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
  expect(retry).toBe(first);
}
/** Two saves that are two creates: the second key is new. */
function expectDifferentKeys(fn: Mock) {
  const keys = keysOf(fn);
  expect(keys).toHaveLength(2);
  expect(keys[1]).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
  expect(keys[1]).not.toBe(keys[0]);
}
/** Save twice on the current step's form (the first attempt answered however the mock says). */
async function saveTwice(fn: Mock) {
  save();
  await calledTimes(fn, 1);
  if (fn === api.createMember || fn === api.createRecord || fn === api.createMeasurement || fn === api.uploadDocument) {
    fireEvent.click(await screen.findByRole("button", { name: "Retry" }));
    await calledTimes(fn, 2);
    return;
  }
  // The failed attempt has settled once Save is enabled again.
  await waitFor(() =>
    expect(
      (within(screen.getByRole("main")).getByRole("button", { name: /^save( anyway)?$/i }) as HTMLButtonElement)
        .disabled,
    ).toBe(false),
  );
  save();
  await calledTimes(fn, 2);
}

const fillMember = async (name: string) => {
  fireEvent.change(await screen.findByLabelText("Their name"), { target: { value: name } });
  fireEvent.change(screen.getByLabelText("Relationship to you"), { target: { value: "Father" } });
};
const fillRecord = async (title: string) =>
  fireEvent.change(await screen.findByLabelText(/^(What is it\?|Condition|Allergy|Medication)$/), { target: { value: title } });
const fillReading = async (value: string) =>
  fireEvent.change(await screen.findByLabelText(/^Value/), { target: { value } });

describe("GettingStartedWizard quick-add keys", () => {
  it.each([2, 3])("retains step %s through a pending save, hide and reopen with the real page", async (step) => {
    const write = step === 2 ? api.createMember : api.createRecord;
    let reject!: (reason: Error) => void;
    write.mockReturnValueOnce(new Promise((_, fail) => { reject = fail; })).mockResolvedValue({ id: "saved" });
    function Host() {
      const [open, setOpen] = useState(true);
      return <><button onClick={() => setOpen(true)}>Replay setup</button>
        <GettingStartedWizard open={open} onOpenChange={setOpen} /></>;
    }
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
    // The wizard reads resolved flags; mount it under the same fixture as the other cases.
    render(<QueryClientProvider client={qc}><ResolvedFlagFixture familyId="f1" userId="u1">
      <Host />
    </ResolvedFlagFixture></QueryClientProvider>);
    fireEvent.click(await screen.findByRole("button", { name: "Get started" }));
    for (let n = 1; n < step; n++) fireEvent.click(screen.getByRole("button", { name: "Skip step" }));
    if (step === 2) await fillMember("Robin"); else await fillRecord("Synthetic condition");
    save();
    await calledTimes(write, 1);
    fireEvent.click(screen.getByRole("button", { name: "Finish later" }));
    fireEvent.click(await screen.findByRole("button", { name: "Leave form" }));
    await waitFor(() => expect(screen.queryByRole("main")).toBeNull());
    await act(async () => { reject(new Error("Response lost")); });
    const replay = screen.getByRole("button", { name: "Replay setup" });
    replay.focus();
    expect(screen.queryByRole("alertdialog")).toBeNull();
    fireEvent.click(replay);
    fireEvent.click(await screen.findByRole("button", { name: "Retry" }));
    await calledTimes(write, 2);
    expect(write.mock.calls[1]).toEqual(write.mock.calls[0]);
    qc.clear();
  });
  it("aMemberStepRetryReusesTheKey", async () => {
    // The person (and their link) may have been saved before the answer was lost: the retry must
    // replay that create, not add a second person.
    api.createMember
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValue({ id: "m-new", display_name: "Jamie" });
    await openAtStep(2);
    await fillMember("Jamie");
    await saveTwice(api.createMember);
    expectSameKey(api.createMember);
    expect(api.createRelationship).not.toHaveBeenCalled();
  });

  it("aDefinitiveAnswerDropsTheMemberStepKey", async () => {
    api.createMember
      .mockRejectedValueOnce(new ApiError(404, "not found", undefined, true))
      .mockResolvedValue({ id: "m-new", display_name: "Jamie" });
    await openAtStep(2);
    await fillMember("Jamie");
    save();
    await screen.findByRole("alert");
    expect(screen.getByRole("button", { name: "Save" })).toHaveProperty("disabled", true);
    expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "I've checked saved history" }));
    fireEvent.click(screen.getByRole("button", { name: "Start a new entry" }));
    expect(api.createMember).toHaveBeenCalledTimes(1);
    await fillMember("Jamie");
    save();
    await calledTimes(api.createMember, 2);
    expectDifferentKeys(api.createMember);
  });

  it("aNewMemberStepFormGetsANewKey", async () => {
    api.createMember.mockResolvedValue({ id: "m-new", display_name: "Jamie" });
    await openAtStep(2);
    await fillMember("Jamie");
    save();
    await calledTimes(api.createMember, 1);
    back(); // the save advanced to the next step; the member form comes back fresh
    await fillMember("Sam");
    save();
    await calledTimes(api.createMember, 2);
    expectDifferentKeys(api.createMember);
  });

  it("aDocumentStepRetryReusesTheKey", async () => {
    api.uploadDocument.mockRejectedValueOnce(new Error("offline")).mockResolvedValue([]);
    await openAtStep(5);
    fireEvent.change(screen.getByLabelText("File"), {
      target: { files: [new File(["x"], "letter.pdf")] },
    });

    await saveTwice(api.uploadDocument);

    const [first, retry] = keysOf(api.uploadDocument);
    expect(first).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
    expect(retry).toBe(first);
  });

  it("anOversizedDocumentStepFileIsRefusedBeforeItIsSent", async () => {
    await openAtStep(5);
    await new Promise((r) => setTimeout(r, 10)); // the cap read resolves
    fireEvent.change(screen.getByLabelText("File"), {
      target: { files: [new File([new Uint8Array(2 * 1024 * 1024)], "mri.pdf")] },
    });

    save();
    await waitFor(() => expect(toast.error).toHaveBeenCalled());
    expect(String(vi.mocked(toast.error).mock.calls[0][0])).toMatch(/mri\.pdf.*1\.0 MB/);
    expect(api.uploadDocument).not.toHaveBeenCalled();
  });

  it("aRecordStepRetryReusesTheKey", async () => {
    api.createRecord.mockRejectedValueOnce(new Error("offline")).mockResolvedValue({ id: "r1" });
    await openAtStep(3);
    await fillRecord("Asthma");
    await saveTwice(api.createRecord);
    expectSameKey(api.createRecord);
  });

  it("aNewRecordStepFormGetsANewKey", async () => {
    api.createRecord.mockResolvedValue({ id: "r1" });
    await openAtStep(3);
    await fillRecord("Asthma");
    save();
    await calledTimes(api.createRecord, 1);
    back();
    await fillRecord("Eczema");
    save();
    await calledTimes(api.createRecord, 2);
    expectDifferentKeys(api.createRecord);
  });

  it("aDefinitiveAnswerDropsTheRecordStepKey", async () => {
    api.createRecord.mockRejectedValueOnce(new ApiError(404, "not found", undefined, true)).mockResolvedValue({ id: "r1" });
    await openAtStep(3);
    await fillRecord("Asthma");
    save();
    await screen.findByRole("alert");
    expect(screen.getByRole("button", { name: "Save" })).toHaveProperty("disabled", true);
    expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "I've checked saved history" }));
    fireEvent.click(screen.getByRole("button", { name: "Start a new entry" }));
    expect(api.createRecord).toHaveBeenCalledTimes(1);
    await fillRecord("Asthma");
    save();
    await calledTimes(api.createRecord, 2);
    expectDifferentKeys(api.createRecord);
  });

  it("aConditionExistsRefusalReadsInPlainWords", async () => {
    api.createRecord.mockRejectedValueOnce(
      new ApiError(409, "That condition is already on this person's record.", { code: "condition_exists", record_id: "r0" }, true),
    );
    await openAtStep(3);
    await fillRecord("Asthma");
    save();
    expect((await screen.findByRole("alert")).textContent).toContain("That condition is already on this person's record.");
  });

  it("a422KeepsTheWizardKey", async () => {
    // Only a 404/409 spends the key: a 422 after a lost first Save may follow a committed
    // record, and a fresh key on the next Save would store it twice.
    api.createRecord
      .mockRejectedValueOnce(new Error("offline"))
      .mockRejectedValueOnce(new ApiError(422, "invalid"))
      .mockResolvedValue({ id: "r1" });
    await openAtStep(3);
    await fillRecord("Asthma");
    await saveTwice(api.createRecord);
    fireEvent.click(await screen.findByRole("button", { name: "Retry" }));
    await calledTimes(api.createRecord, 3);
    const keys = keysOf(api.createRecord);
    expect(keys[0]).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
    expect(keys[1]).toBe(keys[0]);
    expect(keys[2]).toBe(keys[0]);
  });

  it("aMeasurementStepRetryReusesTheKey", async () => {
    api.createMeasurement.mockRejectedValueOnce(new Error("offline")).mockResolvedValue({ id: "x1" });
    await openAtStep(4);
    await fillReading("70");
    await saveTwice(api.createMeasurement);
    expectSameKey(api.createMeasurement);
  });

  it("aNewMeasurementStepFormGetsANewKey", async () => {
    api.createMeasurement.mockResolvedValue({ id: "x1" });
    await openAtStep(4);
    await fillReading("70");
    save();
    await calledTimes(api.createMeasurement, 1);
    back();
    await fillReading("71");
    save();
    await calledTimes(api.createMeasurement, 2);
    expectDifferentKeys(api.createMeasurement);
  });

  // A lost save freezes its reading: the metric cannot switch underneath it, and Retry sends the
  // original metric and value under the original key.
  it("aLostSaveLocksTheMetricAndRetriesTheOriginalReading", async () => {
    api.createMeasurement.mockRejectedValueOnce(new Error("offline")).mockResolvedValue({ id: "x1" });
    await openAtStep(4);
    await fillReading("70");
    save();
    await calledTimes(api.createMeasurement, 1);
    const retry = await screen.findByRole("button", { name: "Retry" });
    expect(screen.getByLabelText("Metric").matches(":disabled")).toBe(true);
    fireEvent.click(retry);
    await calledTimes(api.createMeasurement, 2);
    expect(api.createMeasurement.mock.calls[1][1]).toEqual(api.createMeasurement.mock.calls[0][1]);
    expectSameKey(api.createMeasurement);
  });

  it("aDefinitiveAnswerDropsTheMeasurementStepKey", async () => {
    api.createMeasurement
      .mockRejectedValueOnce(new ApiError(404, "not found", undefined, true))
      .mockResolvedValue({ id: "x1" });
    await openAtStep(4);
    await fillReading("70");
    save();
    await screen.findByRole("alert");
    expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
    // A spent key needs a reviewed, deliberate new intent; nothing is sent automatically.
    fireEvent.click(screen.getByRole("button", { name: "Start a new entry" }));
    fireEvent.click(await screen.findByRole("button", { name: "Start new entry" }));
    expect(api.createMeasurement).toHaveBeenCalledTimes(1);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    save();
    await calledTimes(api.createMeasurement, 2);
    expectDifferentKeys(api.createMeasurement);
  });

  it("aDefinitiveAnswerDropsTheDocumentStepKey", async () => {
    api.uploadDocument.mockRejectedValueOnce(new ApiError(404, "not found", undefined, true)).mockResolvedValue([]);
    await openAtStep(5);
    fireEvent.change(screen.getByLabelText("File"), {
      target: { files: [new File(["x"], "letter.pdf")] },
    });
    // A spent key offers no Retry; a reviewed new entry uploads under a new key.
    save();
    await calledTimes(api.uploadDocument, 1);
    expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
    fireEvent.click(await screen.findByRole("button", { name: "Start a new entry" }));
    fireEvent.click(await screen.findByRole("button", { name: "Start new entry" }));
    await waitFor(() => expect(
      (within(screen.getByRole("main")).getByRole("button", { name: /^save( anyway)?$/i }) as HTMLButtonElement).disabled,
    ).toBe(false));
    save();
    await calledTimes(api.uploadDocument, 2);
    expectDifferentKeys(api.uploadDocument);
  });
});

// ── Round 2 new-user feedback: catalogue typeahead and the footer tick ─────────────────────────

describe("GettingStartedWizard record step typeahead", () => {
  const asthma = { label: "Asthma", icd10: "J45", snomed: "195967001", loinc: "", category: "Condition" };

  it("lists catalogue conditions as you type and stores the chosen term's code", async () => {
    api.conditionCatalog.mockImplementation(async (_f, { q }: { q: string }) => ({
      concepts: q === "asth" ? [asthma] : [],
    }));
    api.createRecord.mockResolvedValue({ id: "r1" });
    await openAtStep(3);
    fireEvent.change(await screen.findByLabelText("Condition"), { target: { value: "asth" } });
    fireEvent.mouseDown(await screen.findByRole("option", { name: /Asthma/ }));
    expect(await screen.findByText("Coded as ICD-10 J45")).toBeTruthy();
    save();
    await calledTimes(api.createRecord, 1);
    expect(api.createRecord.mock.calls[0][1]).toMatchObject({
      record_type: "condition", title: "Asthma", code_system: "icd10", code: "J45", code_display: "Asthma",
    });
  });

  it("changing the type drops a picked term, so its code never rides onto another type", async () => {
    api.conditionCatalog.mockImplementation(async (_f, { q }: { q: string }) => ({
      concepts: q === "asth" ? [asthma] : [],
    }));
    api.createRecord.mockResolvedValue({ id: "r1" });
    await openAtStep(3);
    fireEvent.change(await screen.findByLabelText("Condition"), { target: { value: "asth" } });
    fireEvent.mouseDown(await screen.findByRole("option", { name: /Asthma/ }));
    await screen.findByText("Coded as ICD-10 J45");
    fireEvent.change(screen.getByLabelText("Type"), { target: { value: "allergy" } });
    save();
    await calledTimes(api.createRecord, 1);
    const body = api.createRecord.mock.calls[0][1];
    expect(body).toMatchObject({ record_type: "allergy", title: "Asthma" });
    expect(body.code).toBeUndefined();
    expect(body.code_system).toBeUndefined();
  });

  it("saves a quick record with its date unknown, never today, and can record a year", async () => {
    api.createRecord.mockResolvedValue({ id: "r1" });
    await openAtStep(3);
    await fillRecord("Asthma");
    save();
    await calledTimes(api.createRecord, 1);
    expect(api.createRecord.mock.calls[0][1]).toMatchObject({ title: "Asthma", date_precision: "unknown", occurred_on: null, occurred_year: null });
  });

  it("records a year in the quick record step without inventing a day", async () => {
    api.createRecord.mockResolvedValue({ id: "r1" });
    await openAtStep(3);
    await fillRecord("Asthma");
    fireEvent.click(screen.getByRole("radio", { name: "Year only" }));
    fireEvent.change(screen.getByLabelText("Year"), { target: { value: "2015" } });
    save();
    await calledTimes(api.createRecord, 1);
    expect(api.createRecord.mock.calls[0][1]).toMatchObject({ date_precision: "year", occurred_year: 2015, occurred_on: null });
  });

  it("still saves a term that is not in the catalogue as free text", async () => {
    api.createRecord.mockResolvedValue({ id: "r1" });
    await openAtStep(3);
    await fillRecord("My rare thing");
    save();
    await calledTimes(api.createRecord, 1);
    const body = api.createRecord.mock.calls[0][1];
    expect(body).toMatchObject({ title: "My rare thing" });
    expect(body.code).toBeUndefined();
    expect(body.code_system).toBeUndefined();
  });

});

// A medication added in the record step is a real one: it lives on the Medications page, never as a
// medication record. TWIN: Android OnboardingShellTest / iOS OnboardingWriteSitesTests.
describe("GettingStartedWizard record step, Medication", () => {
  const flags = (medications: boolean) => ({ documents: true, medications });
  const metformin = { id: "c1", name: "Metformin", default_dose: 500, default_unit: "mg", form: "tablet", category: "other", unii: "9100L32L2N" };
  const chooseMedication = () => fireEvent.change(screen.getByLabelText("Type"), { target: { value: "medication" } });
  const nameField = () => screen.findByLabelText("Medication") as Promise<HTMLInputElement>;
  const add = () => fireEvent.click(screen.getByRole("button", { name: "Add medication" }));

  it("saves a picked medication as a real one with its catalogue details and no reminder", async () => {
    api.searchSupplementCatalog.mockImplementation(async (_f: string, q: string) =>
      ({ items: q === "metf" || q === "Metformin" ? [metformin] : [], scope: "full" }));
    api.addSupplement.mockResolvedValue({ id: "med-1" });
    await openAtStep(3, undefined, flags(true));
    chooseMedication();
    fireEvent.change(await nameField(), { target: { value: "metf" } });
    fireEvent.mouseDown(await screen.findByRole("option", { name: /Metformin/ }));
    add();
    await calledTimes(api.addSupplement, 1);
    expect(api.addSupplement.mock.calls[0][1]).toMatchObject({
      member_id: "self-1", kind: "medication", name: "Metformin", dose: 500, dose_unit: "mg", form: "tablet",
      unii_code: "9100L32L2N", schedule: { remind: false },
    });
    expect(await screen.findByText("Log a measurement")).toBeTruthy();
    expect(api.createRecord).not.toHaveBeenCalled();
  });

  it("saves a typed name that is not listed as a real medication, keeping it across a type change", async () => {
    api.addSupplement.mockResolvedValue({ id: "med-1" });
    await openAtStep(3, undefined, flags(true));
    await fillRecord("My rare tablet");
    chooseMedication();
    expect((await nameField()).value).toBe("My rare tablet");
    // Typed text is still guarded after the type changed, in both directions.
    fireEvent.click(screen.getByRole("button", { name: /skip step/i }));
    fireEvent.click(await screen.findByRole("button", { name: "Keep editing" }));
    fireEvent.change(await nameField(), { target: { value: "My rarer tablet" } });
    fireEvent.change(screen.getByLabelText("Type"), { target: { value: "allergy" } });
    expect(((await screen.findByLabelText("Allergy")) as HTMLInputElement).value).toBe("My rarer tablet");
    fireEvent.click(screen.getByRole("button", { name: /skip step/i }));
    fireEvent.click(await screen.findByRole("button", { name: "Keep editing" }));
    chooseMedication();
    await nameField();
    add();
    await calledTimes(api.addSupplement, 1);
    expect(api.addSupplement.mock.calls[0][1]).toMatchObject({ kind: "medication", name: "My rarer tablet", dose: null });
    expect(api.createRecord).not.toHaveBeenCalled();
  });

  it("resends a lost save once under the same key, after leaving and reopening the wizard", async () => {
    api.addSupplement.mockRejectedValueOnce(new Error("Response lost")).mockResolvedValue({ id: "med-1" });
    function Host() {
      const [open, setOpen] = useState(true);
      return <><button onClick={() => setOpen(true)}>Replay setup</button>
        <GettingStartedWizard open={open} onOpenChange={setOpen} /></>;
    }
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
    render(<QueryClientProvider client={qc}><ResolvedFlagFixture familyId="f1" userId="u1" flags={flags(true)}>
      <Host />
    </ResolvedFlagFixture></QueryClientProvider>);
    fireEvent.click(await screen.findByRole("button", { name: "Get started" }));
    for (let n = 1; n < 3; n++) fireEvent.click(screen.getByRole("button", { name: "Skip step" }));
    await fillRecord("Metformin");
    chooseMedication();
    await nameField();
    add();
    await screen.findByRole("button", { name: "Retry" });
    // Another type now would drop the only copy of the unconfirmed save.
    expect((screen.getByLabelText("Type") as HTMLSelectElement).disabled).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "Finish later" }));
    fireEvent.click(await screen.findByRole("button", { name: "Leave form" }));
    await waitFor(() => expect(screen.queryByRole("main")).toBeNull());
    fireEvent.click(screen.getByRole("button", { name: "Replay setup" }));
    fireEvent.click(await screen.findByRole("button", { name: "Retry" }));
    await calledTimes(api.addSupplement, 2);
    expectSameKey(api.addSupplement);
    expect(api.addSupplement.mock.calls[1]).toEqual(api.addSupplement.mock.calls[0]);
    expect(api.createRecord).not.toHaveBeenCalled();
  });

  it("counts a saved medication as the step done, also after a reload", async () => {
    vi.mocked(mockedApi.listSupplements).mockResolvedValue([{ id: "med-1" }] as never);
    renderWizard(undefined, flags(true));
    fireEvent.click(await screen.findByRole("button", { name: /get started/i }));
    for (let n = 1; n < 3; n++) fireEvent.click(screen.getByRole("button", { name: /skip step/i }));
    expect(await screen.findByText("Done")).toBeTruthy();
    expect(screen.getByText("Record a condition, medication or allergy")).toBeTruthy();
    expect(mockedApi.listSupplements).toHaveBeenCalledWith("f1", { kind: "medication", include_inactive: true }, expect.anything());
  });

  it("offers no medication, and reads none, while Medications is switched off", async () => {
    await openAtStep(3, undefined, flags(false));
    expect(screen.getByText("Record a condition or allergy")).toBeTruthy();
    expect([...(screen.getByLabelText("Type") as HTMLSelectElement).options].map((o) => o.value))
      .toEqual(["condition", "allergy", "procedure", "note"]);
    expect(mockedApi.listSupplements).not.toHaveBeenCalled();
  });

  it.each([[true, 0, true], [true, 1, false], [false, 1, true]])(
    "first run with Medications %s and %i medications opens by itself: %s", async (on, count, opens) => {
      unitState.role = "owner";
      Object.assign(authState.user, { unit_system: null, disclaimer_acknowledged_at: "2026-01-01T00:00:00Z" });
      vi.mocked(mockedApi.listSupplements).mockResolvedValue(Array.from({ length: count }, () => ({ id: "med-1" })) as never);
      try {
        renderProvider("/", flags(on));
        if (opens) expect(await screen.findByRole("button", { name: /get started/i })).toBeTruthy();
        else {
          await waitFor(() => expect(mockedApi.listSupplements).toHaveBeenCalled());
          await act(async () => { await new Promise((resolve) => setTimeout(resolve, 50)); });
          expect(screen.queryByRole("main")).toBeNull();
        }
      } finally { delete authState.user.disclaimer_acknowledged_at; }
    });
});

it("opens by itself on a first run while Documents is switched off", async () => {
  unitState.role = "owner";
  Object.assign(authState.user, { unit_system: null, disclaimer_acknowledged_at: "2026-01-01T00:00:00Z" });
  vi.mocked(mockedApi.listDocuments).mockClear();
  try {
    renderProvider("/", { documents: false });
    expect(await screen.findByRole("button", { name: /get started/i })).toBeTruthy();
    expect(screen.queryByText("Upload a document")).toBeNull();
    expect(mockedApi.listDocuments).not.toHaveBeenCalled();
  } finally { delete authState.user.disclaimer_acknowledged_at; }
});

it("waits on a first run while it isn't known whether Documents is on", async () => {
  unitState.role = "owner";
  Object.assign(authState.user, { unit_system: null, disclaimer_acknowledged_at: "2026-01-01T00:00:00Z" });
  // The fixture's flags never land, and the flag request itself fails.
  vi.spyOn(QueryClient.prototype, "setQueryData").mockImplementation(() => undefined);
  try {
    renderProvider();
    await waitFor(() => expect(mockedApi.listRecords).toHaveBeenCalled());
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 50)); });
    expect(screen.queryByRole("main")).toBeNull();
  } finally { delete authState.user.disclaimer_acknowledged_at; }
});

describe("GettingStartedWizard document step footer", () => {
  const choose = (name = "letter.pdf") =>
    fireEvent.change(screen.getByLabelText("File"), { target: { files: [new File(["x"], name)] } });

  it("uploads a chosen file (once, with its name) when the final tick is pressed, instead of skipping it", async () => {
    api.uploadDocument.mockResolvedValue([]);
    const onOpenChange = vi.fn();
    await openAtStep(5, onOpenChange);
    choose();
    fireEvent.change(screen.getByLabelText("Name (optional)"), { target: { value: "  Sleep test results " } });
    fireEvent.click(await screen.findByRole("button", { name: "Upload and continue" }));
    await calledTimes(api.uploadDocument, 1);
    expect(api.uploadDocument.mock.calls[0][1]).toMatchObject({
      member_id: "self-1", display_name: "Sleep test results",
    });
    // The last starter step hands on to the goal question; it no longer closes the wizard.
    expect(await screen.findByText("What do you want to use DossierMD for?")).toBeTruthy();
    expect(onOpenChange).not.toHaveBeenCalled();
    expect(api.uploadDocument).toHaveBeenCalledTimes(1);
  });

  it("keeps the step open, with the file chosen and an error, when the upload fails", async () => {
    api.uploadDocument.mockRejectedValue(new ApiError(422, "That file type is not supported."));
    const onOpenChange = vi.fn();
    await openAtStep(5, onOpenChange);
    choose();
    fireEvent.click(await screen.findByRole("button", { name: "Upload and continue" }));
    await calledTimes(api.uploadDocument, 1);
    expect(await screen.findByRole("alert")).toBeTruthy();
    expect(onOpenChange).not.toHaveBeenCalled();
    expect((screen.getByLabelText("File") as HTMLInputElement).files?.[0]?.name).toBe("letter.pdf");
    expect(screen.getByRole("main")).toBeTruthy();
    // A refusal stored nothing: the footer is still the upload button, enabled for another try,
    // and the plain Skip step never comes back while a file is chosen.
    expect(screen.queryByRole("button", { name: "Skip step" })).toBeNull();
    expect((screen.getByRole("button", { name: "Upload and continue" }) as HTMLButtonElement).disabled).toBe(false);
  });

  it("after a lost answer the footer stays 'Upload and continue' (disabled), never Skip step", async () => {
    api.uploadDocument.mockRejectedValue(new Error("offline"));
    const onOpenChange = vi.fn();
    await openAtStep(5, onOpenChange);
    choose();
    fireEvent.click(await screen.findByRole("button", { name: "Upload and continue" }));
    await calledTimes(api.uploadDocument, 1);
    await screen.findByRole("button", { name: "Retry" });
    expect(screen.queryByRole("button", { name: "Skip step" })).toBeNull();
    expect((screen.getByRole("button", { name: "Upload and continue" }) as HTMLButtonElement).disabled).toBe(true);
    expect(onOpenChange).not.toHaveBeenCalled();
  });

  it("with nothing chosen the same button is Skip step, and it moves on to the goal question", async () => {
    const onOpenChange = vi.fn();
    await openAtStep(5, onOpenChange);
    expect(screen.queryByRole("button", { name: "Upload and continue" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Skip step" }));
    expect(await screen.findByText("What do you want to use DossierMD for?")).toBeTruthy();
    expect(onOpenChange).not.toHaveBeenCalled();
    expect(api.uploadDocument).not.toHaveBeenCalled();
  });
});

// ── The step forms on their own ─────────────────────────────────────────────────────────────────

function renderStep(step: typeof MemberForm, onDone = vi.fn()) {
  const qc = new QueryClient({
    defaultOptions: { mutations: { retry: false }, queries: { retry: false } },
  });
  const Step = step;
  render(
    <QueryClientProvider client={qc}><ResolvedFlagFixture familyId="f1" userId="u1">
      <Step familyId="f1" self={self} onDone={onDone} />
    </ResolvedFlagFixture></QueryClientProvider>,
  );
  return onDone;
}

// The onboarding "log a measurement" step showed a generic "Couldn't log that reading."
// on a bounds rejection, hiding the specific reason the main dialog would show.
describe("GettingStartedWizard MeasurementForm error copy", () => {
  it("surfaces the server's specific bounds message, not a generic failure", async () => {
    api.createMeasurement.mockRejectedValue(
      new ApiError(422, "999 is outside the plausible range for weight"),
    );
    renderStep(MeasurementForm);
    fireEvent.change(screen.getByLabelText(/Value/), { target: { value: "82" } });
    fireEvent.click(screen.getByRole("button", { name: /Save|Log/ }));
    // Inline and persistent beside the retained reading, not a transient toast.
    expect((await screen.findByRole("alert")).textContent).toContain("plausible range");
    expect(screen.getByLabelText(/Value/)).toHaveProperty("value", "82");
  });

  // The step's save refreshed every measurement view, then the server's echo of the
  // same reading refreshed them all again. It now goes through the shared own-write path.
  it("refreshes an open measurement view once — the save's own echo is absorbed", async () => {
    api.createMeasurement.mockResolvedValue({ id: "new" });
    const qc = new QueryClient({
      defaultOptions: { mutations: { retry: false }, queries: { retry: false } },
    });
    const view = vi.fn(async () => []);
    const unsubscribe = new QueryObserver(qc, {
      queryKey: ["measurements", "f1", "self-1"],
      queryFn: view,
    }).subscribe(() => {});
    await waitFor(() => expect(view).toHaveBeenCalledTimes(1));
    setRealtimeStreamLive(true);
    const onDone = vi.fn();
    render(
      <QueryClientProvider client={qc}><ResolvedFlagFixture familyId="f1" userId="u1">
        <MeasurementForm familyId="f1" self={self} onDone={onDone} />
      </ResolvedFlagFixture></QueryClientProvider>,
    );
    fireEvent.change(screen.getByLabelText(/Value/), { target: { value: "82" } });
    fireEvent.click(screen.getByRole("button", { name: /Save|Log/ }));
    await waitFor(() => expect(onDone).toHaveBeenCalled());
    await waitFor(() => expect(view).toHaveBeenCalledTimes(2));
    handleFamilyEvent(qc, "f1", "measurements");
    await new Promise((r) => setTimeout(r, 20));
    expect(view).toHaveBeenCalledTimes(2);
    unsubscribe();
    setRealtimeStreamLive(false);
  });
});

// The onboarding step must reuse the shared soft/hard bounds affordance.
// A first weight of 350 kg (inside the hard limit, above the usual band) was saved without a
// question although the main Log dialog asks — and every later chart starts from it. A US
// account's glucose went up as mmol/L, so "110" was rejected under a unit they never chose.
describe("GettingStartedWizard MeasurementForm bounds", () => {
  afterEach(() => {
    authState.user = { country: "GB" };
  });

  it.each(["0,1999", "650,0001"])("refuses values outside the existing bounds: %s", raw => {
    renderStep(MeasurementForm);
    fireEvent.change(screen.getByLabelText(/Value/), { target: { value: raw } });
    expect(screen.getByRole("button", { name: "Save" })).toHaveProperty("disabled", true);
    expect(screen.getByRole("alert").textContent).toBe("Enter Weight between 0.2 and 650 kg.");
    expect(api.createMeasurement).not.toHaveBeenCalled();
  });
  it("keeps the typed decimal spelling in the first-reading prompt", () => {
    renderStep(MeasurementForm);
    fireEvent.change(screen.getByLabelText(/Value/), { target: { value: "350.00" } });
    expect(screen.getByRole("status").textContent).toBe(
      "350.00 kg is outside the usual entry range of 2–300 kg. Check the value and unit before saving.",
    );
  });

  it("asks before saving an unusual first reading: Save acknowledges, then 'Save anyway' saves", async () => {
    api.createMeasurement.mockResolvedValue({ id: "new" });
    const onDone = renderStep(MeasurementForm);
    fireEvent.change(screen.getByLabelText(/Value/), { target: { value: "350" } });
    expect(screen.getByRole("status").textContent).toBe(
      "350 kg is outside the usual entry range of 2–300 kg. Check the value and unit before saving.",
    );
    expect(screen.queryByRole("button", { name: /Save anyway/ })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /^Save$/ }));
    expect(api.createMeasurement).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: /^Save anyway$/ }));
    await waitFor(() => expect(onDone).toHaveBeenCalledTimes(1));
    expect(api.createMeasurement).toHaveBeenCalledTimes(1);
  });

  it("a new value after the acknowledgement asks again", () => {
    renderStep(MeasurementForm);
    fireEvent.change(screen.getByLabelText(/Value/), { target: { value: "350" } });
    fireEvent.click(screen.getByRole("button", { name: /^Save$/ }));
    fireEvent.change(screen.getByLabelText(/Value/), { target: { value: "360" } });
    expect(screen.getByRole("button", { name: /^Save$/ })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /^Save$/ }));
    expect(api.createMeasurement).not.toHaveBeenCalled();
  });

  it("an ordinary first reading saves on the first click", async () => {
    api.createMeasurement.mockResolvedValue({ id: "new" });
    const onDone = renderStep(MeasurementForm);
    fireEvent.change(screen.getByLabelText(/Value/), { target: { value: "82" } });
    expect(screen.queryByRole("status")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /^Save$/ }));
    await waitFor(() => expect(onDone).toHaveBeenCalledTimes(1));
  });

  it("logs glucose in the account country's unit (mg/dL for a US account)", async () => {
    authState.user = { country: "US" };
    api.createMeasurement.mockResolvedValue({ id: "new" });
    const onDone = renderStep(MeasurementForm);
    fireEvent.change(screen.getByLabelText("Metric"), { target: { value: "blood_glucose" } });
    fireEvent.change(screen.getByLabelText("Value (mg/dL)"), { target: { value: "110" } });
    // 110 mg/dL is an ordinary reading — no question, no mmol/L-scaled limit in the way.
    expect(screen.queryByRole("status")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /^Save$/ }));
    await waitFor(() => expect(onDone).toHaveBeenCalledTimes(1));
    expect(api.createMeasurement.mock.calls[0][1]).toMatchObject({
      metric_type: "blood_glucose",
      unit: "mg/dL",
      value: 110,
    });
  });

  it("keeps mmol/L for glucose outside the mg/dL countries", () => {
    renderStep(MeasurementForm);
    fireEvent.change(screen.getByLabelText("Metric"), { target: { value: "blood_glucose" } });
    expect(screen.getByLabelText("Value (mmol/L)")).toBeTruthy();
  });
});

// The getting-started "add a family member" step created the
// person, then related them in a second request with no catch — a failed relationship read as
// total failure although the person existed, so a retry added them twice.
describe("GettingStartedWizard MemberForm", () => {
  it("adds a relative and their relationship to you in ONE request", async () => {
    api.createMember.mockResolvedValue({ id: "new", display_name: "Ana" });
    const onDone = renderStep(MemberForm);

    fireEvent.change(screen.getByLabelText("Their name"), { target: { value: "Ana" } });
    fireEvent.change(screen.getByLabelText("Relationship to you"), {
      target: { value: "Daughter" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Save/ }));

    await waitFor(() => expect(onDone).toHaveBeenCalledTimes(1));
    expect(api.createMember).toHaveBeenCalledTimes(1);
    const [familyId, body] = api.createMember.mock.calls[0];
    expect(familyId).toBe("f1");
    expect(body).toMatchObject({ display_name: "Ana", sex: "female" });
    expect(body.relationship).toEqual({
      other_member_id: self.id,
      relation_type: "parent",
      new_is_parent: false,
      link_shared_parents: true,
      half: false,
      biological: true,
    });
    expect(api.createRelationship).not.toHaveBeenCalled();
  });

  // The step used to preselect Father, so a relative saved without a deliberate choice
  // was recorded as your father. Nothing is preselected now; "No relationship recorded" is a
  // choice of its own and sends no relationship.
  it("starts on a disabled Choose relationship placeholder and needs a deliberate choice", () => {
    renderStep(MemberForm);
    const select = screen.getByLabelText("Relationship to you") as HTMLSelectElement;
    expect(select.value).toBe("");
    expect((within(select).getByRole("option", { name: "Choose relationship" }) as HTMLOptionElement).disabled).toBe(true);
    fireEvent.change(screen.getByLabelText("Their name"), { target: { value: "Ana" } });
    expect(screen.getByRole("button", { name: /Save/ })).toHaveProperty("disabled", true);
    fireEvent.change(select, { target: { value: "Daughter" } });
    expect(screen.getByText("Ana will be added as your daughter")).toBeTruthy();
    expect(screen.getByRole("button", { name: /Save/ })).toHaveProperty("disabled", false);
  });

  it("saves a deliberate No relationship recorded choice without a relationship", async () => {
    api.createMember.mockResolvedValue({ id: "new", display_name: "Ana" });
    const onDone = renderStep(MemberForm);
    fireEvent.change(screen.getByLabelText("Their name"), { target: { value: "Ana" } });
    fireEvent.change(screen.getByLabelText("Relationship to you"), { target: { value: "none" } });
    expect(screen.getByText("Ana will be added with no relationship recorded")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /Save/ }));
    await waitFor(() => expect(onDone).toHaveBeenCalledTimes(1));
    const [, body] = api.createMember.mock.calls[0];
    expect(body).toEqual({ display_name: "Ana" });
  });

  // Offline, a default ("online") mutation is PAUSED: no request, no error, Save stuck pending —
  // and the POST resumes on reconnect with nobody watching (a person added again meanwhile is
  // duplicated, and its onDone advances a wizard the user may have moved on in).
  it("offline: attempts the save once and fails at once instead of pausing it", async () => {
    api.createMember.mockRejectedValue(new TypeError("Failed to fetch"));
    const onDone = renderStep(MemberForm);
    try {
      act(() => onlineManager.setOnline(false));
      fireEvent.change(screen.getByLabelText("Their name"), { target: { value: "Ana" } });
      fireEvent.change(screen.getByLabelText("Relationship to you"), { target: { value: "Daughter" } });
      fireEvent.click(screen.getByRole("button", { name: /Save/ }));

      await waitFor(() => expect(api.createMember).toHaveBeenCalledTimes(1));
      expect(await screen.findByRole("button", { name: "Retry" })).toHaveProperty("disabled", false);
      expect(screen.getByRole("button", { name: "Save" })).toHaveProperty("disabled", true);
      expect(onDone).not.toHaveBeenCalled();
      act(() => onlineManager.setOnline(true));
      await act(async () => { await Promise.resolve(); });
      expect(api.createMember).toHaveBeenCalledTimes(1);
    } finally {
      act(() => onlineManager.setOnline(true));
    }
  });
});

// DECIMAL_FORM_CASE D03.value
// DECIMAL_FORM_CASE D03.value2
// New setup forms have no numeric prefill; reopening creates a blank draft.
describe("setup decimal boundary", () => {
  it.each(VALID_DECIMAL_FORMS)("commaAndDotReachTheRealSave %s", async (raw, expected) => {
    api.createMeasurement.mockResolvedValue({ id: "new" });
    const onDone = renderStep(MeasurementForm);
    fireEvent.change(screen.getByLabelText("Metric"), { target: { value: "blood_glucose" } });
    const field = screen.getByLabelText("Value (mmol/L)");
    fireEvent.change(field, { target: { value: raw } }); fireEvent.blur(field);
    expect(field).toHaveProperty("value", raw);
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    const confirm = screen.queryByRole("button", { name: "Save anyway" });
    if (confirm) fireEvent.click(confirm);
    await waitFor(() => expect(onDone).toHaveBeenCalledTimes(1));
    expect(api.createMeasurement.mock.calls[0][1]).toMatchObject({ member_id: "self-1", value: expected, unit: "mmol/L" });
  });
  it.each(INVALID_DECIMAL_FORMS)("malformedNonblankBlocksTheRealSave %s", raw => {
    const done = renderStep(MeasurementForm);
    fireEvent.change(screen.getByLabelText(/Value/), { target: { value: raw } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(api.createMeasurement).not.toHaveBeenCalled(); expect(done).not.toHaveBeenCalled();
    expect(screen.getByLabelText(/Value/)).toHaveProperty("value", raw);
  });
  it("keeps the paired comma draft and key after an unconfirmed write", async () => {
    api.createMeasurement.mockRejectedValueOnce(new Error("offline")).mockResolvedValue({ id: "new" });
    const done = renderStep(MeasurementForm);
    fireEvent.change(screen.getByLabelText("Metric"), { target: { value: "blood_pressure" } });
    fireEvent.change(screen.getByLabelText(/Systolic/), { target: { value: "120,5" } });
    fireEvent.change(screen.getByLabelText(/Diastolic/), { target: { value: "80,5" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await calledTimes(api.createMeasurement, 1);
    const retry = await screen.findByRole("button", { name: "Retry" });
    expect(screen.getByRole("button", { name: "Save" })).toHaveProperty("disabled", true);
    expect(done).not.toHaveBeenCalled();
    expect(screen.getByLabelText(/Diastolic/)).toHaveProperty("value", "80,5");
    fireEvent.click(retry);
    await waitFor(() => expect(done).toHaveBeenCalledTimes(1)); expectSameKey(api.createMeasurement);
    expect(api.createMeasurement.mock.calls[1][1]).toMatchObject({ value: 120.5, value2: 80.5 });
  });
});

// ── Goal gate, follow-ups, recap and the discard guard ─────────────────────────────────────────

const GATE_QUESTION = "What do you want to use DossierMD for?";
const page = () => within(screen.getByRole("main"));
const skipStep = () => fireEvent.click(page().getByRole("button", { name: "Skip step" }));

async function openWizard(onOpenChange: (open: boolean) => void = () => {}, flags?: Record<string, boolean>) {
  const queryClient = new QueryClient({
    defaultOptions: { mutations: { retry: false }, queries: { retry: false } },
  });
  render(
    <MemoryRouter><QueryClientProvider client={queryClient}><ResolvedFlagFixture familyId="f1" userId="u1" flags={flags}>
      <GettingStartedWizard open onOpenChange={onOpenChange} />
    </ResolvedFlagFixture></QueryClientProvider></MemoryRouter>,
  );
  fireEvent.click(await screen.findByRole("button", { name: /get started/i }));
}
/** Skip the five starter steps (from the first) and land on the goal question. */
async function openAtGate(onOpenChange: (open: boolean) => void = () => {}, flags?: Record<string, boolean>) {
  await openWizard(onOpenChange, flags);
  for (let i = 0; i < 5; i++) skipStep();
  await screen.findByText(GATE_QUESTION);
}
const cont = () => fireEvent.click(page().getByRole("button", { name: "Continue" }));

describe("GettingStartedWizard goal gate", () => {
  it("follows the five starter steps and offers every goal", async () => {
    await openAtGate();
    expect(page().getAllByRole("checkbox")).toHaveLength(4);
  });

  it("hides the family goal on a one-person unit", async () => {
    capsState.soloMembers = true;
    await openWizard();
    for (let i = 0; i < 4; i++) skipStep(); // the member step is not offered
    await screen.findByText(GATE_QUESTION);
    expect(page().queryByLabelText(/Track my family/)).toBeNull();
    expect(page().getAllByRole("checkbox")).toHaveLength(3);
  });

  it("ticking nothing goes straight to a recap that says nothing was saved", async () => {
    const onOpenChange = vi.fn();
    await openAtGate(onOpenChange);
    cont();
    expect(
      await screen.findByText("Nothing was saved this time. You can add anything later from the menu."),
    ).toBeTruthy();
    expect(vi.mocked(mockedApi.updateProfile)).not.toHaveBeenCalled();
    expect(screen.queryByText(/Step 1 of 0/)).toBeNull();
    fireEvent.click(page().getByRole("button", { name: "Finish" }));
    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false));
  });

  it("saves the ticked goals, then runs their steps in registry order", async () => {
    await openAtGate(undefined, { documents: true, medications: true, labs: true });
    fireEvent.click(page().getByLabelText(/Manage a condition/));
    cont();
    await waitFor(() => expect(vi.mocked(mockedApi.updateProfile)).toHaveBeenCalledWith({ goals: ["condition"] }));
    expect(await screen.findByText("Add a medication")).toBeTruthy();
    expect(screen.getByText(/Step 1 of 2/)).toBeTruthy();
    skipStep();
    expect(await screen.findByText("Add a lab result")).toBeTruthy();
    expect(screen.getByText(/Step 2 of 2/)).toBeTruthy();
    skipStep();
    expect(await screen.findByText(/Nothing was saved this time/)).toBeTruthy();
  });

  it.each([
    ["Medications", { documents: true, medications: false, labs: true }, "Add a lab result", "Add a medication"],
    ["Lab results", { documents: true, medications: true, labs: false }, "Add a medication", "Add a lab result"],
  ])("leaves out the step of a page that is switched off: %s", async (_, flags, shown, hidden) => {
    await openAtGate(undefined, flags);
    fireEvent.click(page().getByLabelText(/Manage a condition/));
    cont();
    expect(await screen.findByText(shown)).toBeTruthy();
    expect(screen.getByText(/Step 1 of 1/)).toBeTruthy();
    expect(screen.queryByText(hidden)).toBeNull();
  });

  it("keeps the goal steps and typed input when a page is switched off after they started", async () => {
    unitState.role = "owner";
    authState.user.goals = ["condition"];
    const flags = { documents: true, medications: true, labs: true };
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
    render(<MemoryRouter><QueryClientProvider client={qc}><ResolvedFlagFixture familyId="f1" userId="u1" flags={flags}>
      <GettingStartedWizard open onOpenChange={() => {}} />
    </ResolvedFlagFixture></QueryClientProvider></MemoryRouter>);
    fireEvent.click(await screen.findByRole("button", { name: /get started/i }));
    for (let i = 0; i < 5; i++) skipStep();
    await screen.findByText(GATE_QUESTION);
    cont();
    fireEvent.change(await screen.findByLabelText("Medication"), { target: { value: "Metformin" } });
    act(() => { qc.setQueryData(["feature-flags", "u1", sessionEpoch(), "f1"], { ...flags, medications: false }); });
    expect((screen.getByLabelText("Medication") as HTMLInputElement).value).toBe("Metformin");
    expect(screen.getByText(/Step 1 of 2/)).toBeTruthy();
    qc.clear();
  });

  it("leaves out both document steps while Documents is switched off", async () => {
    unitState.role = "owner";
    authState.user.goals = ["documents"];
    await openWizard(undefined, { documents: false, email_in: true });
    for (let i = 0; i < 4; i++) { expect(screen.queryByText("Upload a document")).toBeNull(); skipStep(); }
    await screen.findByText(GATE_QUESTION);
    cont();
    expect(await screen.findByText("Set up your email-in address")).toBeTruthy();
    expect(screen.getByText(/Step 1 of 1/)).toBeTruthy();
  });

  it("keeps the document step and its file when Documents is switched off after setup started", async () => {
    const flags = { documents: true };
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
    render(<MemoryRouter><QueryClientProvider client={qc}><ResolvedFlagFixture familyId="f1" userId="u1" flags={flags}>
      <GettingStartedWizard open onOpenChange={() => {}} />
    </ResolvedFlagFixture></QueryClientProvider></MemoryRouter>);
    fireEvent.click(await screen.findByRole("button", { name: /get started/i }));
    for (let i = 0; i < 4; i++) skipStep();
    fireEvent.change(await screen.findByLabelText("File"), { target: { files: [new File(["x"], "letter.pdf")] } });
    act(() => { qc.setQueryData(["feature-flags", "u1", sessionEpoch(), "f1"], { documents: false }); });
    expect((screen.getByLabelText("File") as HTMLInputElement).files?.[0]?.name).toBe("letter.pdf");
    qc.clear();
  });

  it.each([[true, true], [false, false]])("welcome screen with Nutrition %s shows the food units: %s", async (nutrition, shown) => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(<MemoryRouter><QueryClientProvider client={qc}><ResolvedFlagFixture familyId="f1" userId="u1" flags={{ nutrition }}>
      <GettingStartedWizard open onOpenChange={() => {}} />
    </ResolvedFlagFixture></QueryClientProvider></MemoryRouter>);
    expect(await screen.findByLabelText("Measurement units")).toBeTruthy();
    expect(screen.queryByLabelText("Food units") !== null).toBe(shown);
  });

  it("drops steps the user can't do (not a manager) and never shows an empty step", async () => {
    await openAtGate();
    fireEvent.click(page().getByLabelText(/Track everyday health/));
    cont();
    expect(await screen.findByText("Set your targets")).toBeTruthy();
    expect(screen.queryByText("Connect a device")).toBeNull();
    expect(screen.getByText(/Step 1 of 1/)).toBeTruthy();
  });

  it("a failed goals save does not block the wizard", async () => {
    vi.mocked(mockedApi.updateProfile).mockRejectedValueOnce(new Error("offline"));
    await openAtGate();
    fireEvent.click(page().getByLabelText(/Track my family/));
    cont();
    expect(await screen.findByText("Add your close relatives")).toBeTruthy();
  });

  it("Replay pre-ticks the stored goals and ignores unknown ones", async () => {
    authState.user.goals = ["documents", "bogus"];
    await openAtGate();
    expect((page().getByLabelText(/Store documents/) as HTMLInputElement).checked).toBe(true);
    expect((page().getByLabelText(/Manage a condition/) as HTMLInputElement).checked).toBe(false);
  });
});

describe("GettingStartedWizard recap", () => {
  it("lists what was saved with an Open link", async () => {
    api.createRecord.mockResolvedValue({ id: "r1" });
    await openWizard();
    skipStep(); // profile
    skipStep(); // member
    await fillRecord("Asthma");
    save();
    await calledTimes(api.createRecord, 1);
    skipStep(); // measurement
    skipStep(); // document
    await screen.findByText(GATE_QUESTION);
    cont();
    const open = await screen.findByRole("link", { name: "Open Asthma" });
    expect(open.getAttribute("href")).toBe("/history/self-1");
    expect(screen.queryByText(/Nothing was saved this time/)).toBeNull();
  });

  it("lists a saved relative and links to their page", async () => {
    api.createMember.mockResolvedValue({ id: "m-new", display_name: "Robin" });
    await openWizard();
    skipStep(); // profile
    await fillMember("Robin");
    save();
    await calledTimes(api.createMember, 1);
    for (let i = 0; i < 3; i++) skipStep();
    await screen.findByText(GATE_QUESTION);
    cont();
    expect((await screen.findByRole("link", { name: "Open Robin" })).getAttribute("href")).toBe("/people/m-new");
  });
});

describe("GettingStartedWizard birth year", () => {
  it("explains an impossible year beside the field and holds Save", async () => {
    await openWizard();
    const year = screen.getByLabelText("Birth year");
    fireEvent.change(year, { target: { value: "2030" } });
    expect(page().getByRole("alert").textContent).toBe("Birth year can't be in the future.");
    expect((page().getByRole("button", { name: "Save" }) as HTMLButtonElement).disabled).toBe(true);

    // Nothing is wrong yet while a year is still being typed.
    fireEvent.focus(year);
    fireEvent.change(year, { target: { value: "19" } });
    expect(page().queryByRole("alert")).toBeNull();
    fireEvent.blur(year);
    expect(page().getByRole("alert").textContent).toBe("Enter a year from 1850 on, like 1990.");
  });
});

describe("GettingStartedWizard discard guard", () => {
  const typeBirthYear = (v: string) => fireEvent.change(screen.getByLabelText("Birth year"), { target: { value: v } });

  it("asks before Skip step throws typed input away; Keep editing stays", async () => {
    await openWizard();
    typeBirthYear("1990");
    skipStep();
    expect(await screen.findByText("Discard what you've typed?")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Keep editing" }));
    await waitFor(() => expect(screen.queryByText("Discard what you've typed?")).toBeNull());
    expect((screen.getByLabelText("Birth year") as HTMLInputElement).value).toBe("1990");
    skipStep();
    fireEvent.click(await screen.findByRole("button", { name: "Discard" }));
    expect(await screen.findByLabelText("Their name")).toBeTruthy();
  });

  it("asks on Back and on Finish later, and Discard closes the wizard", async () => {
    const onOpenChange = vi.fn();
    await openWizard(onOpenChange);
    typeBirthYear("1990");
    fireEvent.click(page().getByRole("button", { name: /back/i }));
    expect(await screen.findByText("Discard what you've typed?")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Keep editing" }));
    await waitFor(() => expect(screen.queryByText("Discard what you've typed?")).toBeNull());
    fireEvent.click(screen.getByRole("button", { name: "Finish later" }));
    expect(await screen.findByText("Discard what you've typed?")).toBeTruthy();
    expect(onOpenChange).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Discard" }));
    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false));
  });

  it("never asks for a pristine form, or once the typed input is cleared again", async () => {
    await openWizard();
    typeBirthYear("1990");
    typeBirthYear("");
    skipStep();
    expect(screen.queryByText("Discard what you've typed?")).toBeNull();
    expect(await screen.findByLabelText("Their name")).toBeTruthy();
    skipStep();
    expect(screen.queryByText("Discard what you've typed?")).toBeNull();
  });

  it("does not ask again after a successful save", async () => {
    api.createMember.mockResolvedValue({ id: "m-new" });
    await openWizard();
    skipStep();
    await fillMember("Robin");
    save();
    await calledTimes(api.createMember, 1);
    await screen.findByLabelText("What is it?").catch(() => {});
    expect(screen.queryByText("Discard what you've typed?")).toBeNull();
  });

  it("the unconfirmed-save prompt wins over the discard prompt", async () => {
    api.createMember.mockReturnValue(new Promise(() => {}));
    await openWizard();
    skipStep();
    await fillMember("Robin");
    save();
    await calledTimes(api.createMember, 1);
    fireEvent.click(screen.getByRole("button", { name: "Finish later" }));
    expect(await screen.findByText("This save hasn't been confirmed. Leave this form?")).toBeTruthy();
    expect(screen.queryByText("Discard what you've typed?")).toBeNull();
  });
});

describe("GettingStartedWizard required basics", () => {
  beforeEach(() => {
    unitState.role = "owner";
    authState.user.unit_system = null;
    authState.user.disclaimer_acknowledged_at = "2026-01-01T00:00:00Z";
  });
  afterEach(() => { delete authState.user.disclaimer_acknowledged_at; });
  const start = () => screen.getByRole("button", { name: "Get started" });
  const choose = async (label: RegExp, unit_system: string) => {
    fireEvent.click(await screen.findByRole("radio", { name: label }));
    authState.user.unit_system = unit_system; // what the saved account answers
    fireEvent.click(start());
  };

  it("doesn't set up an account again that has its units, even an empty one", async () => {
    authState.user.unit_system = "metric";
    renderProvider();
    await waitFor(() => expect(vi.mocked(mockedApi.listMembers)).toHaveBeenCalled());
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 50)); });
    expect(screen.queryByRole("main")).toBeNull();
  });

  it("stands in for the app as a page, not a dialog, and can't be left before units are chosen", async () => {
    renderProvider();
    const heading = await screen.findByRole("heading", { level: 1, name: "Welcome to DossierMD" });
    expect(document.activeElement).toBe(heading);
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.getByText("page").parentElement?.className).toBe("hidden");
    expect(start()).toHaveProperty("disabled", true);
    expect(page().getByText("Choose your measurement units to continue.")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /finish later|close|skip/i })).toBeNull();
    fireEvent.keyDown(document.activeElement!, { key: "Escape" });
    expect(screen.getByRole("heading", { name: "Welcome to DossierMD" })).toBeTruthy();
    // Nothing is marked, so the person comes back to this page.
    expect(vi.mocked(mockedApi.updateProfile)).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Sign out" }));
    expect(authState.logout).toHaveBeenCalledTimes(1);
  });

  it.each([["Metric", "metric", "c"], ["Imperial", "imperial", "f"]])("saves %s before moving on", async (label, unit_system, temperature_unit) => {
    renderProvider();
    fireEvent.click(await screen.findByRole("radio", { name: new RegExp(label) }));
    fireEvent.click(start());
    expect(await screen.findByText("Complete your profile")).toBeTruthy();
    expect(vi.mocked(mockedApi.updateProfile).mock.calls).toEqual([[{ unit_system, temperature_unit }]]);
    expect(document.activeElement).toBe(screen.getByRole("heading", { level: 1, name: "Get set up" }));
  });

  it("stays on the page, with the choice kept, when saving fails", async () => {
    vi.mocked(mockedApi.updateProfile).mockRejectedValueOnce(new Error("offline"));
    renderProvider();
    fireEvent.click(await screen.findByRole("radio", { name: /Imperial/ }));
    fireEvent.click(start());
    expect((await screen.findByRole("alert")).textContent).toBe("Couldn't save your units. Try again.");
    expect(screen.getByRole("radio", { name: /Imperial/ }).getAttribute("aria-checked")).toBe("true");
    fireEvent.click(start());
    expect(await screen.findByText("Complete your profile")).toBeTruthy();
  });

  it("keeps the choice fixed while it is being saved", async () => {
    vi.mocked(mockedApi.updateProfile).mockReturnValueOnce(new Promise(() => {}));
    renderProvider();
    fireEvent.click(await screen.findByRole("radio", { name: /Metric/ }));
    fireEvent.click(start());
    await waitFor(() => expect(screen.getByRole("radio", { name: /Imperial/ })).toHaveProperty("disabled", true));
  });

  it("asks for the first reading in the chosen units", async () => {
    authState.user.temperature_unit = "f";
    renderProvider();
    await choose(/Imperial/, "imperial");
    for (let i = 0; i < 3; i++) fireEvent.click(await screen.findByRole("button", { name: /skip step/i }));
    expect(await screen.findByLabelText(/\(lb\)/)).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Metric"), { target: { value: "temperature" } });
    expect(await screen.findByLabelText(/\(°F\)/)).toBeTruthy();
    delete authState.user.temperature_unit;
  });

  it("moves focus to the app's heading when nothing opened the page", async () => {
    renderProvider("/", undefined, <RouteFocusFallback label="Home" />);
    await choose(/Metric/, "metric");
    fireEvent.click(await screen.findByRole("button", { name: "Finish later" }));
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole("heading", { name: "Home" })));
  });

  it("brings the app back on Finish later once units are chosen", async () => {
    renderProvider();
    await choose(/Metric/, "metric");
    fireEvent.click(await screen.findByRole("button", { name: "Finish later" }));
    await waitFor(() => expect(screen.queryByRole("main")).toBeNull());
    expect(screen.getByText("page").parentElement?.className).toBe("contents");
    expect(vi.mocked(mockedApi.updateProfile)).toHaveBeenCalledWith({ onboarding: { welcome: "skipped" } });
  });
});

afterEach(() => vi.useRealTimers());

// ── Resuming after a device connect (the callback sends the user back to Home) ─────────────────

const ASTHMA: RecapItem = { kind: "record", id: "r1", label: "Asthma", href: "/history/self-1" };

function renderProvider(path = "/", flags?: Record<string, boolean>, page: ReactNode = <p>page</p>) {
  const queryClient = new QueryClient({
    defaultOptions: { mutations: { retry: false }, queries: { retry: false } },
  });
  render(
    <MemoryRouter initialEntries={[path]}><QueryClientProvider client={queryClient}><ResolvedFlagFixture familyId="f1" userId="u1" flags={flags}>
      <RouteFocusProvider><OnboardingProvider>{page}</OnboardingProvider></RouteFocusProvider>
    </ResolvedFlagFixture></QueryClientProvider></MemoryRouter>,
  );
}

describe("GettingStartedWizard resume", () => {
  beforeEach(() => {
    unitState.role = "owner";
    authState.user.goals = ["everyday"];
  });

  it("keeps the document step after a resume when Documents is switched off meanwhile", async () => {
    saveResume({ userId: "u1", step: "device", saved: [] });
    const flags = { documents: true };
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
    render(<MemoryRouter><QueryClientProvider client={qc}><ResolvedFlagFixture familyId="f1" userId="u1" flags={flags}>
      <OnboardingProvider><p>page</p></OnboardingProvider>
    </ResolvedFlagFixture></QueryClientProvider></MemoryRouter>);
    expect(await screen.findByText("Connect a device")).toBeTruthy();
    back();
    await screen.findByText(GATE_QUESTION);
    back();
    expect(await screen.findByText("Upload a document")).toBeTruthy();
    act(() => { qc.setQueryData(["feature-flags", "u1", sessionEpoch(), "f1"], { documents: false }); });
    expect(screen.getByText("Upload a document")).toBeTruthy();
    qc.clear();
  });

  it("reopens on the device step with the saved items restored, then drops the marker", async () => {
    saveResume({ userId: "u1", step: "device", saved: [ASTHMA] });
    renderProvider();
    expect(await screen.findByText("Connect a device")).toBeTruthy();
    expect(screen.getByText(/Step 1 of 2/)).toBeTruthy();
    expect(sessionStorage.getItem(RESUME_KEY)).toBeNull();
    skipStep(); // device
    skipStep(); // targets
    expect(await screen.findByRole("link", { name: "Open Condition" })).toBeTruthy();
  });

  it("ignores a stale marker", async () => {
    saveResume({ userId: "u1", step: "device", saved: [ASTHMA] }, Date.now() - RESUME_MAX_AGE_MS - 1000);
    renderProvider();
    await waitFor(() => expect(vi.mocked(mockedApi.listMembers)).toHaveBeenCalled());
    expect(screen.queryByRole("main")).toBeNull();
  });

  it("ignores another user's marker", async () => {
    saveResume({ userId: "someone-else", step: "device", saved: [ASTHMA] });
    renderProvider();
    await waitFor(() => expect(vi.mocked(mockedApi.listMembers)).toHaveBeenCalled());
    expect(screen.queryByRole("main")).toBeNull();
  });

  it("waits while the connect is still being finished on the callback page", async () => {
    saveResume({ userId: "u1", step: "device", saved: [ASTHMA] });
    renderProvider("/integrations/callback");
    await waitFor(() => expect(vi.mocked(mockedApi.listMembers)).toHaveBeenCalled());
    expect(screen.queryByRole("main")).toBeNull();
    expect(sessionStorage.getItem(RESUME_KEY)).not.toBeNull();
  });
});

// ── Follow-up steps outlive the dialog (the same rule as the five base steps) ──────────────────

describe("GettingStartedWizard follow-up steps", () => {
  beforeEach(() => {
    unitState.role = "owner";
  });
  const FLAGS = { documents: true, medications: true, labs: true, family_history: true, genetics: true, lab_extraction: true, imaging_viewer: true };

  it.each([
    ["", true],
    [", even with Medications switched off meanwhile", false],
  ])("keeps a follow-up save whose answer was lost when the dialog is left and reopened%s", async (_, stillOn) => {
    authState.user.goals = ["condition"];
    let reject!: (reason: Error) => void;
    api.addSupplement.mockReturnValueOnce(new Promise((_, fail) => { reject = fail; })).mockResolvedValue({ id: "med-1" });
    function Host() {
      const [open, setOpen] = useState(true);
      return <><button onClick={() => setOpen(true)}>Replay setup</button>
        <GettingStartedWizard open={open} onOpenChange={setOpen} /></>;
    }
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
    render(<MemoryRouter><QueryClientProvider client={qc}><ResolvedFlagFixture familyId="f1" userId="u1" flags={FLAGS}>
      <Host />
    </ResolvedFlagFixture></QueryClientProvider></MemoryRouter>);
    fireEvent.click(await screen.findByRole("button", { name: "Get started" }));
    for (let i = 0; i < 5; i++) skipStep();
    await screen.findByText(GATE_QUESTION);
    cont();
    fireEvent.change(await screen.findByLabelText("Medication"), { target: { value: "Metformin" } });
    fireEvent.click(await screen.findByRole("button", { name: /add medication/i }));
    await calledTimes(api.addSupplement, 1);
    fireEvent.click(screen.getByRole("button", { name: "Finish later" }));
    fireEvent.click(await screen.findByRole("button", { name: "Leave form" }));
    await waitFor(() => expect(screen.queryByRole("main")).toBeNull());
    await act(async () => { reject(new Error("Response lost")); });
    act(() => { qc.setQueryData(["feature-flags", "u1", sessionEpoch(), "f1"], { ...FLAGS, medications: stillOn }); });
    fireEvent.click(screen.getByRole("button", { name: "Replay setup" }));
    expect(await screen.findByText("Add a medication")).toBeTruthy();
    expect((screen.getByLabelText("Medication") as HTMLInputElement).value).toBe("Metformin");
    fireEvent.click(await screen.findByRole("button", { name: "Retry" }));
    await calledTimes(api.addSupplement, 2);
    expect(api.addSupplement.mock.calls[1]).toEqual(api.addSupplement.mock.calls[0]);
    qc.clear();
  });

  it("stays on the same follow-up step when the email_in flag resolves after it is shown", async () => {
    authState.user.goals = ["documents", "everyday"];
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
    render(<MemoryRouter><QueryClientProvider client={qc}><ResolvedFlagFixture familyId="f1" userId="u1" flags={{ ...FLAGS, email_in: false }}>
      <GettingStartedWizard open onOpenChange={() => {}} />
    </ResolvedFlagFixture></QueryClientProvider></MemoryRouter>);
    fireEvent.click(await screen.findByRole("button", { name: /get started/i }));
    for (let i = 0; i < 5; i++) skipStep();
    await screen.findByText(GATE_QUESTION);
    cont();
    await screen.findByText("Upload more documents");
    skipStep();
    expect(await screen.findByText("Connect a device")).toBeTruthy();
    act(() => { qc.setQueryData(["feature-flags", "u1", sessionEpoch(), "f1"], { ...FLAGS, email_in: true }); });
    await waitFor(() => expect(screen.getByText(/Step 3 of 4/)).toBeTruthy());
    expect(screen.getByText("Connect a device")).toBeTruthy();
    expect(screen.queryByText("Set up your email-in address")).toBeNull();
    qc.clear();
  });
});
