import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { clearUserFormatPreferences, setUserFormatPreferences } from "@/lib/utils";
import userEvent from "@testing-library/user-event";
import type { ReactElement, ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi, type Mock } from "vitest";
import { api, ApiError, NetworkError } from "@/lib/api";
import { clearPrivateOmitted, notePrivateOmitted, PRIVATE_NONE_SHOWN } from "@/lib/privateOmitted";
import type { DocumentCollection, DocumentMeta, LabPanel, Measurement, MedicalRecord, Member, WorkoutSession } from "@/lib/types";
import { useMeasurementSeries, type MeasurementSeriesResult } from "@/lib/useMeasurementSeries";
import { ResolvedFlagFixture } from "@/test/ResolvedFlagFixture";
import { AllergiesCard } from "./AllergiesCard";
import { AssessmentsCard } from "./AssessmentsCard";
import { DosesCard } from "./DosesCard";
import { ExerciseCard } from "./ExerciseCard";
import { LabResultsCard } from "./LabResultsCard";
import { MeasurementsCard } from "./MeasurementsCard";
import { NutritionCard } from "./NutritionCard";
import { PersonTimeline } from "./PersonTimeline";
import { RelationshipsCard } from "./RelationshipsCard";
import { SleepCard } from "./SleepCard";
import { SupplementsCard } from "./SupplementsCard";
import { historyPageOf } from "@/lib/historyPage";
import { LAB_DISCLAIMER } from "@/lib/labs";

/**
 * Failed reads on the person-profile cards: queries do not retry, so a REJECTED read is not loading
 * either, and `(query.data ?? [])` typeset it as the person's empty list — "None recorded." under
 * Allergies, "No active medications.", "No doses logged.", "Nothing dated yet." A pending read
 * said the same thing for as long as it took to land. Both are false clinical negatives: a
 * negative may only be rendered from a read that LANDED.
 */

const flags = vi.hoisted(() => ({ off: new Set<string>() }));

it("formats nutrition sparkline dates in tooltips without changing day totals", async () => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date("2026-06-22T12:00:00Z"));
  setUserFormatPreferences({ country: "GB", timezone: "UTC" });
  try {
    vi.mocked(api.listFoodEntries).mockResolvedValue(historyPageOf([{ logged_on: "2026-06-22", nutrients: { calories: 500 } }] as Awaited<ReturnType<typeof api.listFoodEntries>>["items"]));
    renderUi(<NutritionCard familyId="f1" member={member} />);
    expect(await screen.findByTitle("22/06/2026: 500 kcal")).toBeTruthy();
    act(() => setUserFormatPreferences({ country: "US", timezone: "UTC" }));
    expect(screen.getByTitle("06/22/2026: 500 kcal")).toBeTruthy();
    expect(screen.getByText("500 / 2000 kcal")).toBeTruthy();
  } finally {
    cleanup(); clearUserFormatPreferences(); vi.useRealTimers();
  }
});

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/components/WriteGate", () => ({
  WriteGate: ({ children }: { children: ReactNode }) => <>{children}</>,
}));
// Leaves with reads or canvases of their own; not what is under test here.
vi.mock("@/components/MeasurementChart", () => ({ MeasurementChart: () => <div>chart</div> }));
vi.mock("@/components/AddLabPanelDialog", () => ({ AddLabPanelDialog: () => null }));
vi.mock("@/components/RecordDetailDialog", () => ({ RecordDetailDialog: () => null }));
vi.mock("@/components/EventDetailDialog", () => ({ EventDetailDialog: () => null }));
vi.mock("@/components/DocumentViewer", () => ({ DocumentViewer: ({ trigger }: { trigger: ReactNode }) => <>{trigger}</> }));
vi.mock("@/components/DicomSeriesViewer", () => ({ DicomSeriesViewer: () => null }));
vi.mock("@/components/AddMeasurementDialog", () => ({ AddMeasurementDialog: () => null }));
vi.mock("@/components/TakeAssessmentDialog", () => ({ TakeAssessmentDialog: () => null }));
vi.mock("@/components/AddSleepDialog", () => ({ AddSleepDialog: () => null }));
// The chart's series hook is stubbed; the card's index read (listMeasurementIndex) stays real,
// so it reads through the mocked api.getMeasurementIndex below.
vi.mock("@/lib/useMeasurementSeries", async (original) => ({
  ...await original<typeof import("@/lib/useMeasurementSeries")>(),
  useMeasurementSeries: vi.fn(() => ({ points: [], grain: "raw", note: null })),
}));
vi.mock("@/lib/useRegimenOverlay", () => ({
  useRegimenOverlayControl: () => ({ lanes: [], shownLanes: [], selected: null, setSelected: vi.fn() }),
}));
vi.mock("@/lib/api", async (original) => {
  const actual = await original<typeof import("@/lib/api")>();
  return {
    ...actual,
    api: {
      ...actual.api,
      listRecords: vi.fn(),
      listSupplements: vi.fn(),
      listLabPanels: vi.fn(),
      getLabCatalog: vi.fn(),
      analyteTrend: vi.fn(),
      listDoses: vi.fn(),
      createDose: vi.fn(),
      deleteDose: vi.fn(),
      listEvents: vi.fn(),
      listDocuments: vi.fn(),
      listCollections: vi.fn(),
      listEpisodes: vi.fn(),
      listMeasurements: vi.fn(),
      getMeasurementIndex: vi.fn(),
      listMetricRanges: vi.fn(),
      getQuestionnaireCatalog: vi.fn(),
      listAssessments: vi.fn(),
      listWorkouts: vi.fn(),
      getWorkoutGoal: vi.fn(),
      listFoodEntries: vi.fn(),
      getNutritionGoal: vi.fn(),
      unitUsage: vi.fn(),
      listRelationships: vi.fn(),
      listMembers: vi.fn(),
      createRelationship: vi.fn(),
      listSleep: vi.fn(),
    },
  };
});

const member = { id: "m1", display_name: "Robin", is_self: false } as Member;
const offline = () => Promise.reject(new Error("network unavailable"));
const never = () => new Promise<never>(() => {});

function renderUi(ui: ReactElement) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 }, mutations: { retry: false } },
  });
  // The real providers with the policy already resolved; `flags.off` switches a page off.
  const resolved = Object.fromEntries(
    ["documents", "labs", "episodes", "imaging_viewer", "record_explanations"].map((key) => [key, !flags.off.has(key)]),
  );
  return render(
    <QueryClientProvider client={client}>
      <ResolvedFlagFixture familyId="f1" flags={resolved}>
        <MemoryRouter>{ui}</MemoryRouter>
      </ResolvedFlagFixture>
    </QueryClientProvider>,
  );
}

const readFailed = (subject: string) =>
  screen.findByText(`We can't tell you about ${subject} yet — this didn't load. Nothing has been lost.`);

beforeEach(() => {
  vi.mocked(useMeasurementSeries).mockReturnValue({
    units:[], retainedCount:0,
    points: [], grain: "raw", note: null,
  } as unknown as MeasurementSeriesResult);
  flags.off.clear();
  vi.mocked(api.getLabCatalog).mockResolvedValue({ analytes: [] } as never);
  vi.mocked(api.getQuestionnaireCatalog).mockResolvedValue({ questionnaires: [] } as never);
  vi.mocked(api.getWorkoutGoal).mockResolvedValue({} as never);
  vi.mocked(api.getNutritionGoal).mockResolvedValue({} as never);
  vi.mocked(api.unitUsage).mockResolvedValue({} as never);
  for (const fn of [
    api.listRecords,
    api.listSupplements,
    api.listLabPanels,
    api.analyteTrend,
    api.listDoses,
    api.listEvents,
    api.listDocuments,
    api.listCollections,
    api.listEpisodes,
    api.listMeasurements,
    api.listMetricRanges,
    api.listAssessments,
    api.listWorkouts,
    api.listFoodEntries,
    api.listRelationships,
    api.listMembers,
    api.listSleep,
  ]) {
    vi.mocked(fn).mockReset().mockResolvedValue([] as never);
  }
  vi.mocked(api.getMeasurementIndex).mockReset().mockResolvedValue({ complete: true, readings: [] });
  // The history reads answer pages.
  for (const fn of [api.listLabPanels, api.analyteTrend, api.listEpisodes, api.listWorkouts, api.listFoodEntries]) {
    vi.mocked(fn).mockResolvedValue(historyPageOf([]) as never);
  }
  vi.mocked(api.createDose).mockReset();
  vi.mocked(api.createRelationship).mockReset();
});
afterEach(() => cleanup());

describe("AllergiesCard", () => {
  const card = () => renderUi(<AllergiesCard familyId="f1" member={member} />);

  it("does not say 'None recorded.' when the allergy read failed, and offers Try again", async () => {
    vi.mocked(api.listRecords).mockImplementation(offline);
    card();
    await readFailed("this person's allergies");
    expect(screen.queryByText(/None recorded/)).toBeNull();

    vi.mocked(api.listRecords).mockResolvedValue([]);
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText(/None recorded/)).toBeTruthy();
  });

  it("does not say 'None recorded.' while the allergy read is still pending", async () => {
    vi.mocked(api.listRecords).mockImplementation(never);
    card();
    expect(await screen.findByText("Checking this person's allergies…")).toBeTruthy();
    expect(screen.queryByText(/None recorded/)).toBeNull();
  });

  it("still says 'None recorded.' when the read landed empty", async () => {
    card();
    expect(await screen.findByText(/None recorded/)).toBeTruthy();
  });
});

describe("AllergiesCard on a device without the private key", () => {
  it("does not say 'None recorded.' when a private entry was left out", async () => {
    vi.mocked(api.listRecords).mockResolvedValue([]);
    notePrivateOmitted(`/families/f1/records?member_id=${member.id}`, true);
    renderUi(<AllergiesCard familyId="f1" member={member} />);
    expect(await screen.findByText(PRIVATE_NONE_SHOWN, { exact: false })).toBeTruthy();
    expect(screen.queryByText(/None recorded/)).toBeNull();
    act(() => clearPrivateOmitted());
  });
});

describe("SupplementsCard", () => {
  it("does not say 'No active medications.' when the medications read failed", async () => {
    vi.mocked(api.listSupplements).mockImplementation(offline);
    renderUi(<SupplementsCard familyId="f1" member={member} kind="medication" />);
    await readFailed("this person's medications");
    expect(screen.queryByText(/No active medications/)).toBeNull();
    expect(screen.getByRole("button", { name: "Try again" })).toBeTruthy();
  });

  it("does not say 'No active supplements.' while the read is still pending", async () => {
    vi.mocked(api.listSupplements).mockImplementation(never);
    renderUi(<SupplementsCard familyId="f1" member={member} />);
    expect(await screen.findByText("Checking this person's supplements…")).toBeTruthy();
    expect(screen.queryByText(/No active supplements/)).toBeNull();
  });

  it("still says 'No active medications.' when the read landed empty", async () => {
    renderUi(<SupplementsCard familyId="f1" member={member} kind="medication" />);
    expect(await screen.findByText(/No active medications/)).toBeTruthy();
  });
});

describe("LabResultsCard", () => {
  const card = () => renderUi(<LabResultsCard familyId="f1" member={member} />);
  const hba1c = {
    id: "p1",
    member_id: "m1",
    panel_name: "Diabetes check",
    collected_on: "2026-01-02",
    results: [{ id: "lr1", analyte: "hba1c", value: 6.2, unit: "%" }],
  } as unknown as LabPanel;

  it("does not say 'No test results yet.' when the panels read failed", async () => {
    vi.mocked(api.listLabPanels).mockImplementation(offline);
    card();
    await readFailed("this person's test results");
    expect(screen.queryByText(/No test results yet/)).toBeNull();
  });

  it("does not say 'No test results yet.' while the panels read is still pending", async () => {
    vi.mocked(api.listLabPanels).mockImplementation(never);
    card();
    expect(await screen.findByText("Checking this person's test results…")).toBeTruthy();
    expect(screen.queryByText(/No test results yet/)).toBeNull();
  });

  it("does not say the analyte was never recorded when its trend read failed", async () => {
    vi.mocked(api.listLabPanels).mockResolvedValue(historyPageOf([hba1c]));
    vi.mocked(api.analyteTrend).mockImplementation(offline);
    card();
    expect(await screen.findByText(/We can't tell you about the .* trend yet/)).toBeTruthy();
    expect(screen.queryByText(/No trend yet/)).toBeNull();
  });

  it("closes the panels on the lab disclaimer, never a general reference range", async () => {
    vi.mocked(api.listLabPanels).mockResolvedValue(historyPageOf([hba1c]));
    vi.mocked(api.analyteTrend).mockImplementation(never);
    card();
    expect(await screen.findByText(LAB_DISCLAIMER)).toBeTruthy();
    expect(screen.queryByText(/general reference range/)).toBeNull();
  });

  it("does not say the analyte was never recorded while its trend read is pending", async () => {
    vi.mocked(api.listLabPanels).mockResolvedValue(historyPageOf([hba1c]));
    vi.mocked(api.analyteTrend).mockImplementation(never);
    card();
    expect(await screen.findByText(/Checking the .* trend…/)).toBeTruthy();
    expect(screen.queryByText(/No trend yet/)).toBeNull();
  });
});

describe("DosesCard", () => {
  const card = () => renderUi(<DosesCard familyId="f1" member={member} />);

  it("does not say 'No doses logged.' when the doses read failed, and offers Try again", async () => {
    vi.mocked(api.listDoses).mockImplementation(offline);
    card();
    await readFailed("this person's doses");
    expect(screen.queryByText(/No doses logged/)).toBeNull();

    vi.mocked(api.listDoses).mockResolvedValue([]);
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText(/No doses logged/)).toBeTruthy();
  });

  it("does not say 'No doses logged.' while the doses read is still pending", async () => {
    vi.mocked(api.listDoses).mockImplementation(never);
    card();
    expect(await screen.findByText("Checking this person's doses…")).toBeTruthy();
    expect(screen.queryByText(/No doses logged/)).toBeNull();
  });
});

describe("LogDoseDialog amount", () => {
  const openForm = async () => {
    renderUi(<DosesCard familyId="f1" member={member} />);
    await userEvent.click(await screen.findByRole("button", { name: /log dose/i }));
    const dialog = await screen.findByRole("dialog");
    fireEvent.change(within(dialog).getByLabelText("Name"), { target: { value: "Ibuprofen" } });
    return dialog;
  };

  it("refuses zero and below without sending", async () => {
    const dialog = await openForm();
    const amount = within(dialog).getByLabelText("Amount");
    for (const raw of ["0", "0,0", "-6"]) {
      fireEvent.change(amount, { target: { value: raw } });
      expect(within(dialog).getByRole("alert").textContent).toBe("Enter a positive amount.");
      fireEvent.submit(dialog.querySelector("form")!);
    }
    expect(api.createDose).not.toHaveBeenCalled();
  });

  it("sends a blank amount as no amount, and says what blank means", async () => {
    vi.mocked(api.createDose).mockResolvedValue({ id: "d1" } as never);
    const dialog = await openForm();
    const descriptions = () =>
      (within(dialog).getByLabelText("Amount").getAttribute("aria-describedby") ?? "")
        .split(" ")
        .map((id) => document.getElementById(id)?.textContent);
    expect(descriptions()).toContain(
      "Leave the amount blank for the usual dose. Insulin with no amount is left out of charts and totals.",
    );
    fireEvent.change(within(dialog).getByLabelText("Type"), { target: { value: "medication" } });
    expect(descriptions()).toContain("Leave the amount blank for the usual dose.");
    fireEvent.submit(dialog.querySelector("form")!);
    await waitFor(() => expect(api.createDose).toHaveBeenCalledTimes(1));
    expect(vi.mocked(api.createDose).mock.calls[0][1].amount).toBeNull();
  });
});

describe("LogDoseDialog idempotency", () => {
  type Call = [string, Record<string, unknown>, { idempotencyKey?: string } | undefined];
  const keys = () =>
    (vi.mocked(api.createDose) as Mock).mock.calls.map((c) => (c as Call)[2]?.idempotencyKey);

  const logDose = async (n: number) => {
    const dialog = screen.getByRole("dialog");
    fireEvent.change(within(dialog).getByLabelText("Name"), { target: { value: "Insulin (rapid)" } });
    fireEvent.submit(dialog.querySelector("form")!);
    await waitFor(() => expect(api.createDose).toHaveBeenCalledTimes(n));
  };
  // After an unconfirmed save the dialog offers "Retry" (same key, same details); after a
  // definitive refusal it says the attempt can't be retried and offers "Start a new entry".
  const retry = async (n: number) => {
    await userEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(api.createDose).toHaveBeenCalledTimes(n));
  };
  const startNewEntry = async () => {
    await userEvent.click(await within(screen.getByRole("dialog")).findByRole("button", { name: "Start a new entry" }));
    // A duplicate-risk confirmation follows ("Check your saved history first…").
    await userEvent.click(await screen.findByRole("button", { name: "Start new entry" }));
    await waitFor(() => expect(screen.getAllByRole("dialog")).toHaveLength(1));
  };
  // The dialog is the Doses card's own (quick add logs a tracked dose through QuickDoseDialog),
  // so it is opened from the card's trigger.
  const open = async () => {
    await userEvent.click(await screen.findByRole("button", { name: /log dose/i }));
    await screen.findByRole("dialog");
  };

  it("aDoseRetryReusesTheKey", async () => {
    vi.mocked(api.createDose)
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValue({ id: "d1" } as never);
    renderUi(<DosesCard familyId="f1" member={member} />);
    await open();
    await logDose(1);
    await retry(2);

    const [first, retried] = keys();
    expect(first).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
    expect(retried).toBe(first);
    // "When" is pinned in the form, so the retry is the same dose at the same moment.
    const bodies = vi.mocked(api.createDose).mock.calls.map((c) => c[1]);
    expect(bodies[1].taken_at).toBe(bodies[0].taken_at);
  });

  it("aNewDoseAfterASaveGetsANewKey", async () => {
    vi.mocked(api.createDose).mockResolvedValue({ id: "d1" } as never);
    renderUi(<DosesCard familyId="f1" member={member} />);
    await open();
    await logDose(1);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    await open();
    await logDose(2);

    const [first, second] = keys();
    expect(second).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
    expect(second).not.toBe(first);
  });

  // An edge proxy's 429/408, or a 422/403 raised before the handler, never consulted the key: an
  // earlier attempt whose response was lost may already have logged this dose, so a fresh key on
  // the next press would log it twice (8 units of insulin, twice).
  it.each([429, 408, 422, 403])("aRetryAfterA%sKeepsTheDoseKey", async (status) => {
    vi.mocked(api.createDose)
      .mockRejectedValueOnce(new ApiError(status, "Try again later", undefined, status === 422))
      .mockResolvedValue({ id: "d1" } as never);
    renderUi(<DosesCard familyId="f1" member={member} />);
    await open();
    await logDose(1);
    // A 422 is the form's own validation answer: it stays editable and resubmits.
    if (status === 422) await logDose(2);
    else await retry(2);

    const [first, retried] = keys();
    expect(first).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
    expect(retried).toBe(first);
  });

  // 409: the key itself refused (already used for a different request). 404: the person is gone.
  // No retry under that key can ever succeed, so the next Log is a fresh create.
  it.each([409, 404])("aDefinitiveAnswerDropsTheDoseKey (%s)", async (status) => {
    vi.mocked(api.createDose)
      .mockRejectedValueOnce(new ApiError(status, "Idempotency-Key reused", undefined, true))
      .mockResolvedValue({ id: "d1" } as never);
    renderUi(<DosesCard familyId="f1" member={member} />);
    await open();
    await logDose(1);
    await startNewEntry();
    await logDose(2);

    const [first, second] = keys();
    expect(second).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
    expect(second).not.toBe(first);
  });
});

/**
 * The rest of the person page's cards: the same `?? []` turned a failed or pending read
 * into "No measurements yet." (and a failed PHQ-9 read into "No assessments yet."). A failed read
 * says so with a Try again; a pending one says "Checking…"; the empty copy only from a landed read.
 */
const offlineNet = () => Promise.reject(new NetworkError());

it("shows LoadError instead of a chart when the measurement-series read fails", async () => {
  vi.mocked(api.getMeasurementIndex).mockResolvedValue({ complete: true, readings: [
    {
      id: "reading",
      member_id: member.id,
      metric_type: "weight",
      unit: "kg",
      value: 72,
      value2: null,
      custom_metric: null,
      notes: null,
      source: "manual",
      measured_at: new Date().toISOString(),
    },
  ] });
  const retry = vi.fn();
  vi.mocked(useMeasurementSeries).mockReturnValue({
    units:[], retainedCount:0,
    points: [],
    grain: "raw",
    note: null,
    error: new ApiError(409, "measurement_data_unreadable"),
    refetch: retry,
  } as unknown as MeasurementSeriesResult);
  renderUi(<MeasurementsCard familyId="f1" member={member} />);
  expect((await screen.findByRole("alert")).textContent).toContain(
    "Could not load measurement history",
  );
  expect(screen.queryByText("chart")).toBeNull();
  expect(screen.queryByText(/No readings|No measurements yet/)).toBeNull();
  await userEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(retry).toHaveBeenCalledOnce();
});

it("lists a dense series from the index alone, without its 90 days of readings", async () => {
  const glucose = (n: number) => ({
    id: `g${n}`, member_id: member.id, metric_type: "blood_glucose", unit: "mmol/L", value: 5 + n / 10, value2: null,
    canonical_value: 5 + n / 10, canonical_value2: null, canonical_unit: "mmol/L", canonical_status: "ready", canonical_version: 1,
    custom_metric: null, notes: null, source: "manual", measured_at: new Date(Date.now() - n * 60_000).toISOString(),
  }) as Measurement;
  vi.mocked(api.getMeasurementIndex).mockResolvedValue({ complete: false, readings: Array.from({ length: 9 }, (_, n) => glucose(8 - n)) });
  renderUi(<MeasurementsCard familyId="f1" member={member} />);

  await userEvent.click(await screen.findByRole("button", { name: "Recent readings (8)" }));
  expect((await screen.findAllByText(/5\.7/)).length).toBeGreaterThan(0); // the eighth newest
  expect(screen.queryByText(/5\.8/)).toBeNull(); // the ninth only says that there are more
  expect(api.listMeasurements).not.toHaveBeenCalled();
});

const EMPTY_COPY = /No .* (yet|logged)/;

describe.each([
  {
    name: "Measurements",
    card: () => <MeasurementsCard familyId="f1" member={member} />,
    read: () => vi.mocked(api.getMeasurementIndex),
    landedEmpty: () => ({ complete: true, readings: [] }),
    subject: "this person's measurements",
    empty: /No measurements yet/,
  },
  {
    name: "Assessments",
    card: () => <AssessmentsCard familyId="f1" member={member} />,
    read: () => vi.mocked(api.listAssessments),
    subject: "this person's assessments",
    empty: /No assessments yet/,
  },
  {
    name: "Exercise",
    card: () => <ExerciseCard familyId="f1" member={member} />,
    read: () => vi.mocked(api.listWorkouts),
    landedEmpty: () => historyPageOf([]),
    subject: "this person's workouts",
    empty: /No workouts logged/,
  },
  {
    name: "Nutrition",
    card: () => <NutritionCard familyId="f1" member={member} />,
    read: () => vi.mocked(api.listFoodEntries),
    landedEmpty: () => historyPageOf([]),
    subject: "this person's food log",
    empty: /No food logged/,
  },
  {
    name: "Relationships",
    card: () => <RelationshipsCard familyId="f1" member={member} />,
    read: () => vi.mocked(api.listRelationships),
    subject: "this person's relationships",
    empty: /No relationships yet/,
  },
] as { name: string; card: () => ReactElement; read: () => unknown; landedEmpty?: () => unknown; subject: string; empty: RegExp }[])("$name card", ({ name, card, read, landedEmpty, subject, empty }) => {
  it(`a${name}CardReadThatFailedIsNotEmpty`, async () => {
    (read() as Mock).mockImplementation(offlineNet);
    renderUi(card());
    await readFailed(subject);
    expect(screen.getByRole("alert")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Try again" })).toBeTruthy();
    expect(screen.queryByText(EMPTY_COPY)).toBeNull();

    // Try again re-reads; an empty answer that LANDED may say so.
    (read() as Mock).mockResolvedValue(landedEmpty ? landedEmpty() : []);
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText(empty)).toBeTruthy();
  });

  it(`a${name}CardReadStillPendingSaysChecking`, async () => {
    (read() as Mock).mockImplementation(never);
    renderUi(card());
    expect(await screen.findByText(`Checking ${subject}…`)).toBeTruthy();
    expect(screen.queryByText(EMPTY_COPY)).toBeNull();
  });

  it(`a${name}CardReadThatLandedEmptySaysSo`, async () => {
    renderUi(card());
    expect(await screen.findByText(empty)).toBeTruthy();
  });
});

describe("SleepCard", () => {
  it("aSleepCardReadStillPendingSaysChecking", async () => {
    vi.mocked(api.listSleep).mockImplementation(never);
    renderUi(<SleepCard familyId="f1" member={member} />);
    expect(await screen.findByText("Checking this person's sleep…")).toBeTruthy();
    expect(screen.queryByText(/No sleep logged yet/)).toBeNull();
  });

  it("still says 'No sleep logged yet.' when the read landed empty", async () => {
    renderUi(<SleepCard familyId="f1" member={member} />);
    expect(await screen.findByText(/No sleep logged yet/)).toBeTruthy();
  });
});

describe("RelationshipsCard create key", () => {
  // A 422 is answered before the handler reserves the key, so the earlier attempt it answers wrote
  // nothing under it — but an attempt before THAT may have gone unanswered and committed. Keeping
  // the key is harmless; dropping it could add the same relationship twice.
  it("aRelationshipAddAnswered422KeepsItsKey", async () => {
    const bob = { id: "m2", display_name: "Bob" } as Member;
    vi.mocked(api.listMembers).mockResolvedValue([member, bob]);
    vi.mocked(api.createRelationship)
      .mockRejectedValueOnce(new ApiError(422, "bad", undefined, true))
      .mockResolvedValue({ id: "e1" } as never);
    renderUi(<RelationshipsCard familyId="f1" member={member} />);
    const person = await screen.findByRole("combobox", { name: "Person" });
    await waitFor(() => expect(within(person).queryByText("Bob")).not.toBeNull());
    fireEvent.change(person, { target: { value: bob.id } });
    const add = () => fireEvent.click(screen.getByRole("button", { name: /^add$/i }));
    add();
    await waitFor(() => expect(api.createRelationship).toHaveBeenCalledTimes(1));
    await waitFor(() =>
      expect(screen.getByRole("button", { name: /^add$/i })).toHaveProperty("disabled", false),
    );
    add();
    await waitFor(() => expect(api.createRelationship).toHaveBeenCalledTimes(2));

    type Call = [string, unknown, { idempotencyKey?: string } | undefined];
    const [first, retry] = (vi.mocked(api.createRelationship) as Mock).mock.calls.map(
      (c) => (c as Call)[2]?.idempotencyKey,
    );
    expect(first).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
    expect(retry).toBe(first);
  });
});

describe("PersonTimeline", () => {
  const timeline = () =>
    renderUi(<PersonTimeline familyId="f1" memberId="m1" memberName="Robin" />);
  const flu = {
    id: "r1",
    member_id: "m1",
    record_type: "condition",
    title: "Asthma",
    occurred_on: "2024-03-01",
  } as MedicalRecord;

  it("does not say 'Nothing dated yet' when one of its reads failed, and names it", async () => {
    vi.mocked(api.listLabPanels).mockImplementation(offline);
    timeline();
    await readFailed("this person's test results");
    expect(screen.queryByText(/Nothing dated yet/)).toBeNull();
  });

  it("names every category that failed and keeps the entries that did load", async () => {
    vi.mocked(api.listRecords).mockResolvedValue([flu]);
    vi.mocked(api.listLabPanels).mockImplementation(offline);
    vi.mocked(api.listDocuments).mockImplementation(offline);
    timeline();
    await readFailed("this person's test results and documents");
    expect(screen.getByText("Asthma")).toBeTruthy();

    // Try again re-reads only what failed.
    vi.mocked(api.listLabPanels).mockResolvedValue(historyPageOf([]));
    vi.mocked(api.listDocuments).mockResolvedValue([]);
    const recordsCalls = vi.mocked(api.listRecords).mock.calls.length;
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(screen.queryByText(/We can't tell you about/)).toBeNull());
    expect(vi.mocked(api.listRecords).mock.calls.length).toBe(recordsCalls);
    expect(screen.getByText("Asthma")).toBeTruthy();
  });

  it("does not say 'Nothing dated yet' while its reads are still pending", async () => {
    vi.mocked(api.listEvents).mockImplementation(never);
    timeline();
    expect(await screen.findByText("Checking this person's history…")).toBeTruthy();
    expect(screen.queryByText(/Nothing dated yet/)).toBeNull();
  });

  it("still says 'Nothing dated yet' when every read landed empty, episodes switched off", async () => {
    // A disabled query never lands; it must not hold the timeline on "Checking" for good.
    flags.off.add("episodes");
    timeline();
    expect(await screen.findByText(/Nothing dated yet/)).toBeTruthy();
    expect(api.listEpisodes).not.toHaveBeenCalled();
  });
});


describe("ExerciseCard account dates", () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date("2026-06-22T12:00:00Z"));
    setUserFormatPreferences({ country: "GB", timezone: "Asia/Kathmandu" }, { locale: "en-US", timezone: "America/New_York" });
  });
  afterEach(() => { cleanup(); clearUserFormatPreferences(); vi.useRealTimers(); });

  it.each([["2026-06-22", "22 Jun", "Jun 22"], ["2026-02-29", "Date unavailable", "Date unavailable"]])(
    "formats a recent session's original civil date and updates in place: %s", async (day, gb, us) => {
      const session: WorkoutSession = {
        id: "walk", member_id: member.id, performed_on: day, activity_type: "walking", title: "Walk",
        status: "completed", started_at: null, ended_at: null, source: "manual", position: 0, notes: null,
        exercises: [], duration_min: 30,
      };
      vi.mocked(api.listWorkouts).mockResolvedValue(historyPageOf([session]));
      renderUi(<ExerciseCard familyId="f1" member={member} />);
      const label = () => screen.getByText("Walk").nextElementSibling!.textContent;
      await screen.findByText("Walk");
      expect(label()).toBe(`${gb} · 30m`);
      act(() => setUserFormatPreferences({ country: "US", timezone: "Asia/Kathmandu" }, { locale: "en-GB", timezone: "UTC" }));
      expect(label()).toBe(`${us} · 30m`);
    },
  );
});


describe("PersonTimeline original document dates", () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date("2026-06-22T12:00:00Z"));
    setUserFormatPreferences({ country: "GB", timezone: "Asia/Kathmandu" }, { locale: "en-US", timezone: "America/New_York" });
    flags.off.add("imaging_viewer");
  });
  afterEach(() => { cleanup(); clearUserFormatPreferences(); vi.useRealTimers(); });

  it.each(["document", "collection"])("groups a %s upload by its displayed year and regroups on mounted timezone changes", async (kind) => {
    const created = "2026-12-31T23:30:00Z";
    if (kind === "document") {
      const rows: DocumentMeta[] = ["2026-12-31", null].map((date, index) => ({
        id: `d${index}`, member_id: member.id, collection_id: null, filename: index ? "Uploaded document" : "Civil document",
        content_type: "application/pdf", size_bytes: 1000, document_type: "other", document_date: date,
        exclude_from_processing: false, parse_status: "parsed", extracted_count: 0, created_at: created, linked_record_ids: [], tags: [],
      }));
      vi.mocked(api.listDocuments).mockResolvedValue(rows);
    } else {
      const rows: DocumentCollection[] = ["2026-12-31", null].map((date, index) => ({
        id: `c${index}`, member_id: member.id, name: index ? "Uploaded collection" : "Civil collection",
        document_type: "imaging", collection_date: date, document_count: 3, size_bytes: 1000, created_at: created, linked_record_ids: [],
      }));
      vi.mocked(api.listCollections).mockResolvedValue(rows);
    }
    setUserFormatPreferences({ country: "GB", timezone: "UTC" });
    renderUi(<PersonTimeline familyId="f1" memberId={member.id} memberName="Robin" />);
    await screen.findByText(`Uploaded ${kind}`);
    expect(within(screen.getByRole("region", { name: "Entries from 2026" })).getByText(`Uploaded ${kind}`)).toBeTruthy();
    const calls = [vi.mocked(api.listDocuments).mock.calls.length, vi.mocked(api.listCollections).mock.calls.length];
    act(() => setUserFormatPreferences({ country: "GB", timezone: "Asia/Kathmandu" }));
    const nextYear = screen.getByRole("region", { name: "Entries from 2027" });
    expect(within(nextYear).getByText(`Uploaded ${kind}`)).toBeTruthy();
    expect(within(nextYear).getByText(/1 Jan 2027/)).toBeTruthy();
    expect(within(screen.getByRole("region", { name: "Entries from 2026" })).getByText(`Civil ${kind}`)).toBeTruthy();
    act(() => setUserFormatPreferences({ country: "US", timezone: "America/Los_Angeles" }));
    expect(screen.queryByRole("region", { name: "Entries from 2027" })).toBeNull();
    expect(within(screen.getByRole("region", { name: "Entries from 2026" })).getByText(`Uploaded ${kind}`)).toBeTruthy();
    expect(screen.getAllByText(/Dec 31, 2026/)).toHaveLength(2);
    expect([vi.mocked(api.listDocuments).mock.calls.length, vi.mocked(api.listCollections).mock.calls.length]).toEqual(calls);
  });

  it.each(["document", "collection"])("formats a %s fallback as a full instant while civil days and year grouping stay stable", async (kind) => {
    const created = "2026-06-22T23:30:00Z";
    if (kind === "document") {
      const rows: DocumentMeta[] = ["2026-06-22", null].map((date, index) => ({
        id: `d${index}`, member_id: member.id, collection_id: null, filename: index ? "Uploaded document" : "Civil document",
        content_type: "application/pdf", size_bytes: 1000, document_type: "other", document_date: date,
        exclude_from_processing: false, parse_status: "parsed", extracted_count: 0, created_at: created, linked_record_ids: [], tags: [],
      }));
      vi.mocked(api.listDocuments).mockResolvedValue(rows);
    } else {
      const rows: DocumentCollection[] = ["2026-06-22", null].map((date, index) => ({
        id: `c${index}`, member_id: member.id, name: index ? "Uploaded collection" : "Civil collection",
        document_type: "imaging", collection_date: date, document_count: 3, size_bytes: 1000, created_at: created, linked_record_ids: [],
      }));
      vi.mocked(api.listCollections).mockResolvedValue(rows);
    }
    renderUi(<PersonTimeline familyId="f1" memberId={member.id} memberName="Robin" />);
    const dateOf = (title: string) => screen.getByText(title).nextElementSibling!.textContent;
    await screen.findByText(`Uploaded ${kind}`);
    expect(dateOf(`Uploaded ${kind}`)).toContain("23 Jun 2026");
    expect(dateOf(`Civil ${kind}`)).toContain("22 Jun 2026");
    expect(screen.getByRole("region", { name: "Entries from 2026" })).toBeTruthy();
    act(() => setUserFormatPreferences({ country: "US", timezone: "Asia/Kathmandu" }, { locale: "en-GB", timezone: "UTC" }));
    expect(dateOf(`Uploaded ${kind}`)).toContain("Jun 23, 2026");
    expect(dateOf(`Civil ${kind}`)).toContain("Jun 22, 2026");
    expect(screen.getByRole("region", { name: "Entries from 2026" })).toBeTruthy();
  });
});


describe("PersonTimeline mounted episode zone", () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date("2026-06-22T12:00:00Z"));
    setUserFormatPreferences({ country: "GB", timezone: "UTC" }, { locale: "en-US", timezone: "America/New_York" });
  });
  afterEach(() => { cleanup(); clearUserFormatPreferences(); vi.useRealTimers(); });

  it("recomputes the episode day when the account zone changes without changing props or query data", async () => {
    const episodes = [{ id: "episode-1", member_id: member.id, started_at: "2026-06-22T23:30:00Z", ended_at: null,
      kind: "migraine", severity: null, notes: null, fields: null }];
    vi.mocked(api.listEpisodes).mockResolvedValue(historyPageOf(episodes));
    renderUi(<PersonTimeline familyId="f1" memberId={member.id} memberName="Robin" />);
    const title = await screen.findByText("Migraine");
    const dateLine = () => title.nextElementSibling!.textContent;
    expect(dateLine()).toContain("22 Jun 2026");
    const calls = vi.mocked(api.listEpisodes).mock.calls.length;
    act(() => setUserFormatPreferences({ country: "GB", timezone: "Asia/Kathmandu" }, { locale: "en-US", timezone: "America/New_York" }));
    expect(screen.getByText("Migraine")).toBe(title);
    expect(dateLine()).toContain("23 Jun 2026");
    expect(api.listEpisodes).toHaveBeenCalledTimes(calls);
  });
});
