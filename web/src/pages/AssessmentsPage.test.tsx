// The daily mood check-in UPSERTS: a second tap on the same day corrects the first answer rather
// than appending a conflicting row. That rests on the scale
// staying disabled until today's list has been refetched — the next tap looks for today's reading
// in it. The refetch is the one ownWrite starts, and the card waits for it by
// returning awaitOwnRefresh(qc, <its exact key>) from onSuccess. A typo in that key, or dropping
// the `return`, would re-enable the scale at the HTTP response and silently bring the duplicate
// rows back — these tests pin the wiring at the page.
//
// The harness mocks every api MUTATION method (.storybook/vitest.setup.ts), so writes never reach
// fetch: they are read from its `__storyMutations` log. GETs go through a fetch spy.
import { onlineManager, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { StrictMode } from "react";
import { MemoryRouter, Route, Routes, useLocation, useNavigate, type NavigateFunction } from "react-router-dom";
import { toast, type Action } from "sonner";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fetchUrl } from "@/test/fetchUrl";
import { demoMe, demoMembers, demoUnit } from "../../.storybook/withApp";
import { api, ApiError, NetworkError } from "@/lib/api";
import { createQueryClient } from "@/lib/queryClient";
import { setRealtimeStreamLive } from "@/lib/realtime";
import type { Assessment, Measurement, QuestionnaireCatalog, QuestionnaireDef, Role } from "@/lib/types";
import { formatDate, today, setUserTimeZone, effectiveTimeZone } from "@/lib/utils";
import { ActiveMemberProvider } from "@/providers/ActiveMemberProvider";
import { AuthContext } from "@/providers/AuthProvider";
import { UnitContext } from "@/providers/UnitProvider";
import { AssessmentsPage } from "./AssessmentsPage";

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

const mutationLog = () =>
  (globalThis as unknown as { __storyMutations: { method: string; body?: Record<string, unknown> }[] })
    .__storyMutations;

function json(body: unknown) {
  return { ok: true, status: 200, statusText: "OK", json: async () => body } as unknown as Response;
}

const moodRow = (value: number): Measurement =>
  ({
    id: "mood_1",
    member_id: "mem_self",
    metric_type: "other",
    custom_metric: "mood",
    value,
    value2: null,
    unit: "",
    measured_at: `${today()}T09:00:00Z`,
    notes: null,
    source: "manual",
  }) as Measurement;

/** Today's check-in list, served from `rows`, each response held until `release()`. */
function serveToday() {
  const net = {
    rows: [] as Measurement[],
    gets: 0,
    release: () => {},
  };
  let gate: Promise<void> = Promise.resolve();
  const hold = () => {
    gate = new Promise((r) => (net.release = r));
  };
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
    const url = fetchUrl(input);
    if (url.pathname.endsWith("/measurements") && url.searchParams.get("start")?.startsWith(today())) {
      net.gets++;
      await gate;
      return json(net.rows);
    }
    return new Promise<Response>(() => {});
  });
  return { net, hold };
}

let navigate: NavigateFunction;
function Location() {
  navigate = useNavigate();
  const location = useLocation();
  return <span data-testid="location">{`${location.pathname}${location.search}`}</span>;
}

function mount(
  defs: QuestionnaireDef[] = [],
  assessments: Assessment[] = [],
  entry = "/assessments/mem_self",
  options: { role?: Role; isDemo?: boolean; catalogLoaded?: boolean; historyLoaded?: boolean; membersLoaded?: boolean } = {},
) {
  const qc = createQueryClient();
  if (options.membersLoaded !== false) qc.setQueryData(["members", "fam_demo"], demoMembers);
  if (options.catalogLoaded !== false) qc.setQueryData(["questionnaire-catalog", "fam_demo"], { questionnaires: defs });
  if (options.historyLoaded !== false) qc.setQueryData(["assessments", "fam_demo", "mem_self"], assessments);
  // No check-in yet today.
  qc.setQueryData(["measurements", "fam_demo", "mem_self", "mood", today(), effectiveTimeZone()], []);
  render(
    <StrictMode><QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[entry]}>
        <Location />
        <AuthContext.Provider
          value={{
            user: { ...demoMe, is_demo: options.isDemo ?? false },
            loading: false,
            sessionUnverified: false,
            login: async () => null,
            completeTwofa: async () => {},
            loginWithPasskey: async () => {},
            logout: () => {},
            refreshUser: async () => {},
          }}
        >
          <UnitContext.Provider
            value={{ units: [demoUnit], activeUnit: { ...demoUnit, role: options.role ?? demoUnit.role }, setActiveUnitId: () => {} }}
          >
            <ActiveMemberProvider>
              <Routes>
                <Route path="/assessments" element={<AssessmentsPage />} />
                <Route path="/assessments/:memberId" element={<AssessmentsPage />} />
              </Routes>
            </ActiveMemberProvider>
          </UnitContext.Provider>
        </AuthContext.Provider>
      </MemoryRouter>
    </QueryClientProvider></StrictMode>,
  );
  return qc;
}

const moodButton = (n: number) => screen.getByRole("button", { name: `Mood ${n} of 10` }) as HTMLButtonElement;
const tick = () => new Promise((r) => setTimeout(r, 30));

describe("AssessmentsPage daily mood check-in", () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
    vi.clearAllMocks();
    localStorage.clear();
    setRealtimeStreamLive(false);
  });

  it("keeps the scale disabled until today's list is refetched, so a second tap corrects instead of duplicating", async () => {
    const { net, hold } = serveToday();
    mount();
    const base = mutationLog().length;
    const writes = () => mutationLog().slice(base);

    // First tap: no reading yet today, so it creates one. The server now holds it, but its
    // list response is held back.
    net.rows = [moodRow(3)];
    hold();
    fireEvent.click(await screen.findByRole("button", { name: "Mood 3 of 10" }));
    await waitFor(() => expect(writes().map((w) => w.method)).toEqual(["createMeasurement"]));
    await waitFor(() => expect(net.gets).toBe(1)); // the own-write refresh reached today's list
    await tick();
    // Still pending: a tap now would read the stale (empty) list and append a second row.
    expect(moodButton(8).disabled).toBe(true);

    net.release();
    await waitFor(() => expect(moodButton(8).disabled).toBe(false));
    expect(screen.getByText("today: 3/10")).toBeTruthy();

    // Second tap corrects today's reading.
    fireEvent.click(moodButton(8));
    await waitFor(() => expect(writes()).toHaveLength(2));
    expect(writes()[1]).toMatchObject({ method: "updateMeasurement", body: { value: 8 } });
    expect(writes().filter((w) => w.method === "createMeasurement")).toHaveLength(1);
  });
});


const attribution = "Example rights notice. Reproduced with permission of the example rights holder.";
const ad8: QuestionnaireDef = {
  key: "ad8", name: "AD8", short_name: "AD8", category: "cognitive", attribution,
  available_for_new: false,
  description: "Cognitive screener.", instructions: "Choose one answer.",
  disclaimer: "Screening aid.", citation: "Example et al.", higher_is_worse: true,
  sex: null, min_age: null, max_age: null, max_score: 1, item_flags: [],
  questions: [{ id: "q1", text: "Example item about daily memory", input: "choice",
    count_min: 0, count_max: 1, options: [{ label: "No", value: 0 }, { label: "Yes", value: 1 }] }],
  bands: [{ min: 0, max: 1, label: "Low risk", severity: "none", advice: "" }],
};
const available: QuestionnaireDef = { ...ad8, key: "phq9", name: "Available PHQ-9", short_name: "PHQ-9", available_for_new: true };
const ad8Rows: Assessment[] = ["2026-10-10", "2026-10-09"].map((day, index) => ({
  id: `ad8_${index}`, member_id: "mem_self", questionnaire_key: "ad8", taken_on: day,
  score: 0, max_score: 1, interpretation: "Low risk", severity: "none", band_severity: "none",
  flags: [], answers: { q1: 0 }, notes: null, created_at: `${day}T09:00:00Z`,
}));

describe("first catalogue read failures", () => {
  afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.clearAllMocks(); localStorage.clear(); sessionStorage.clear(); });

  const message = "We can't tell you about questionnaires yet — this didn't load. Nothing has been lost.";
  const catalog: QuestionnaireCatalog = {
    questionnaires: [{ ...ad8, available_for_new: false }, { ...available, available_for_new: true }],
    crisis_resources: { country: null, emergency_hint: "Synthetic guidance.", fallback_url: "https://example.test/help", lines: [] },
  };

  it("runs an offline first catalogue read with the app defaults and offers Retry", async () => {
    const read = vi.spyOn(api, "getQuestionnaireCatalog").mockRejectedValueOnce(new NetworkError()).mockResolvedValue(catalog);
    act(() => onlineManager.setOnline(false));
    const qc = mount([], [], "/assessments/mem_self", { catalogLoaded: false });
    try {
      expect((await screen.findByRole("alert")).textContent).toBe(message);
      expect(read).toHaveBeenCalledTimes(1);
      expect(qc.getQueryState(["questionnaire-catalog", "fam_demo"])?.fetchStatus).toBe("idle");
      expect(screen.queryByText("No assessments yet")).toBeNull();
      fireEvent.click(screen.getByRole("button", { name: "Try again", description: message }));
      expect(await screen.findByText("No assessments yet")).toBeTruthy();
    } finally {
      qc.clear();
      act(() => onlineManager.setOnline(true));
    }
  });

  it("shows the people first-read error without a URL member and recovers on Retry", async () => {
    vi.spyOn(api, "listMembers").mockRejectedValueOnce(new NetworkError()).mockResolvedValue(demoMembers);
    mount([], [], "/assessments", { membersLoaded: false });
    const people = "We can't tell you about people yet — this didn't load. Nothing has been lost.";
    expect((await screen.findByRole("alert")).textContent).toBe(people);
    expect(screen.queryByRole("status", { name: "Loading" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Try again", description: people }));
    expect(await screen.findByText("No assessments yet")).toBeTruthy();
  });

  it("hides a known empty history through first catalogue failure and held Retry", async () => {
    let resolve!: (value: QuestionnaireCatalog) => void;
    const retry = new Promise<QuestionnaireCatalog>((done) => { resolve = done; });
    vi.spyOn(api, "getQuestionnaireCatalog").mockRejectedValueOnce(new Error("Catalogue unavailable")).mockReturnValueOnce(retry);
    mount([], [], "/assessments/mem_self", { catalogLoaded: false });
    expect((await screen.findByRole("alert")).textContent).toBe(message);
    expect(screen.queryByText("No assessments yet")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    await screen.findByRole("status", { name: "Loading" });
    expect(screen.queryByText("No assessments yet")).toBeNull();
    await act(async () => { resolve(catalog); });
    expect(await screen.findByText("No assessments yet")).toBeTruthy();
    expect(screen.queryByText(message)).toBeNull();
  });

  it("keeps the loading treatment, shows the read error instead of an empty history, and recovers on Retry", async () => {
    let rejectFirst!: (error: Error) => void;
    let resolveRetry!: (value: typeof catalog) => void;
    const first = new Promise<typeof catalog>((_, reject) => { rejectFirst = reject; });
    const retry = new Promise<typeof catalog>((resolve) => { resolveRetry = resolve; });
    vi.spyOn(api, "getQuestionnaireCatalog").mockReturnValueOnce(first).mockReturnValueOnce(retry);
    mount([], ad8Rows, "/assessments/mem_self", { catalogLoaded: false });
    expect(screen.getByRole("status")).toBeTruthy();
    expect(screen.queryByText("No assessments yet")).toBeNull();

    await act(async () => { rejectFirst(new Error("Catalogue unavailable")); });
    expect((await screen.findByRole("alert")).textContent).toBe(message);
    expect(screen.queryByText("No assessments yet")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(screen.getByRole("status")).toBeTruthy());
    expect(screen.queryByText(message)).toBeNull();
    expect(screen.queryByText("No assessments yet")).toBeNull();

    await act(async () => { resolveRetry(catalog); });
    expect(await screen.findByText("AD8", { selector: "p" })).toBeTruthy();
    expect(screen.queryByText(message)).toBeNull();
    expect(screen.queryByText("No assessments yet")).toBeNull();
  });

  it("lets the header Take dialog recover the same failed catalogue for both the dialog and the page", async () => {
    const read = vi.spyOn(api, "getQuestionnaireCatalog").mockRejectedValue(new Error("Catalogue unavailable"));
    mount([], ad8Rows, "/assessments/mem_self", { catalogLoaded: false });
    await screen.findByText(message);
    fireEvent.click(screen.getByRole("button", { name: "Take questionnaire" }));
    const dialog = await screen.findByRole("dialog");
    expect((await within(dialog).findByRole("alert")).textContent).toBe(message);
    expect(screen.queryByText("No assessments yet")).toBeNull();

    read.mockResolvedValue(catalog);
    fireEvent.click(within(dialog).getByRole("button", { name: "Try again" }));
    expect(await within(dialog).findByRole("button", { name: /Available PHQ-9/ })).toBeTruthy();
    expect(await screen.findByText("AD8", { selector: "p" })).toBeTruthy();
    expect(screen.queryByText(message)).toBeNull();
  });

  it("keeps the cached catalogue and history after a failed refresh", async () => {
    let resolve!: (value: QuestionnaireCatalog) => void;
    const retry = new Promise<QuestionnaireCatalog>((done) => { resolve = done; });
    const read = vi.spyOn(api, "getQuestionnaireCatalog").mockRejectedValue(new Error("Catalogue unavailable"));
    const qc = mount([ad8], ad8Rows);
    expect(await screen.findByText("AD8", { selector: "p" })).toBeTruthy();
    await act(async () => { await qc.refetchQueries({ queryKey: ["questionnaire-catalog", "fam_demo"] }); });
    expect(qc.getQueryState(["questionnaire-catalog", "fam_demo"])?.status).toBe("error");
    expect((await screen.findByRole("alert")).textContent).toBe(message);
    expect(screen.getByText("AD8", { selector: "p" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "History (2)" })).toBeTruthy();
    expect(screen.getByText(/^Latest .* · /).textContent).toContain(formatDate(ad8Rows[0].taken_on));
    expect(screen.queryByText("No assessments yet")).toBeNull();
    read.mockReturnValueOnce(retry);
    fireEvent.click(screen.getByRole("button", { name: "Try again", description: message }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Checking…", description: message }).hasAttribute("disabled")).toBe(true));
    expect(screen.getByText("AD8", { selector: "p" })).toBeTruthy();
    await act(async () => { resolve(catalog); });
    await waitFor(() => expect(screen.queryByText(message)).toBeNull());
    expect(screen.getByRole("button", { name: "History (2)" })).toBeTruthy();
  });
});

describe("assessment history reads", () => {
  afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.clearAllMocks(); localStorage.clear(); sessionStorage.clear(); });
  const message = "We can't tell you about this person's assessments yet — this didn't load. Nothing has been lost.";

  it("shows the failed first history read instead of an empty invitation, keeps Retry pending, and recovers", async () => {
    let resolve!: (rows: Assessment[]) => void;
    const retry = new Promise<Assessment[]>((done) => { resolve = done; });
    vi.spyOn(api, "listAssessments").mockRejectedValueOnce(new Error("History unavailable")).mockReturnValueOnce(retry);
    mount([ad8], [], "/assessments/mem_self", { historyLoaded: false });
    expect((await screen.findByRole("alert")).textContent).toBe(message);
    expect(screen.queryByText("No assessments yet")).toBeNull();
    expect(screen.queryByRole("button", { name: "Take your first questionnaire" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(screen.getByRole("status", { name: "Loading" })).toBeTruthy());
    expect(screen.queryByText(message)).toBeNull();
    expect(screen.queryByText("No assessments yet")).toBeNull();

    await act(async () => { resolve(ad8Rows); });
    expect(await screen.findByText("AD8", { selector: "p" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "History (2)" })).toBeTruthy();
    expect(screen.queryByText(message)).toBeNull();
  });

  it("keeps cached history and an answered questionnaire after a failed history refresh", async () => {
    vi.spyOn(api, "listAssessments").mockRejectedValue(new Error("History unavailable"));
    const qc = mount([ad8, available], ad8Rows, "/assessments/mem_self?take=phq9");
    const dialog = await screen.findByRole("dialog");
    fireEvent.click(within(dialog).getByRole("radio", { name: "Yes" }));
    await act(async () => { await qc.refetchQueries({ queryKey: ["assessments", "fam_demo", "mem_self"] }); });
    expect(qc.getQueryState(["assessments", "fam_demo", "mem_self"])?.status).toBe("error");
    // "Web uses one stable alert text node"; the styled sentence is inside it.
    expect((await screen.findByText(message)).closest('[role="alert"]')?.textContent).toBe(message);
    expect(screen.getByText("AD8", { selector: "p" })).toBeTruthy();
    expect(within(screen.getByRole("dialog")).getByRole("radio", { name: "Yes" }).getAttribute("aria-checked")).toBe("true");
    expect(screen.queryByText("No assessments yet")).toBeNull();
  });

  it("retries a cached history failure without hiding the retained results", async () => {
    let resolve!: (rows: Assessment[]) => void;
    const retry = new Promise<Assessment[]>((done) => { resolve = done; });
    vi.spyOn(api, "listAssessments").mockRejectedValueOnce(new Error("History unavailable")).mockReturnValueOnce(retry);
    const qc = mount([ad8], ad8Rows);
    await act(async () => { await qc.refetchQueries({ queryKey: ["assessments", "fam_demo", "mem_self"] }); });
    expect((await screen.findByRole("alert")).textContent).toBe(message);
    fireEvent.click(screen.getByRole("button", { name: "Try again", description: message }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Checking…", description: message }).hasAttribute("disabled")).toBe(true));
    expect(screen.getByRole("button", { name: "History (2)" })).toBeTruthy();
    expect(screen.queryByText("No assessments yet")).toBeNull();
    await act(async () => { resolve(ad8Rows); });
    await waitFor(() => expect(screen.queryByText(message)).toBeNull());
    expect(screen.getByText("AD8", { selector: "p" })).toBeTruthy();
  });

  it("keeps results and answers with both refresh errors visible", async () => {
    vi.spyOn(api, "getQuestionnaireCatalog").mockRejectedValue(new Error("Catalogue unavailable"));
    vi.spyOn(api, "listAssessments").mockRejectedValue(new Error("History unavailable"));
    const qc = mount([ad8, available], ad8Rows, "/assessments/mem_self?take=phq9");
    const dialog = await screen.findByRole("dialog");
    fireEvent.click(within(dialog).getByRole("radio", { name: "Yes" }));
    await act(async () => {
      await qc.refetchQueries({ queryKey: ["questionnaire-catalog", "fam_demo"] });
      await qc.refetchQueries({ queryKey: ["assessments", "fam_demo", "mem_self"] });
    });
    // "Web uses one stable alert text node"; the styled sentence is inside it.
    expect((await screen.findByText(message)).closest('[role="alert"]')?.textContent).toBe(message);
    const catalogMessage = "We can't tell you about questionnaires yet — this didn't load. Nothing has been lost.";
    expect(await screen.findAllByText(catalogMessage)).toHaveLength(2);
    expect(screen.getByText("AD8", { selector: "p" })).toBeTruthy();
    expect(within(screen.getByRole("dialog")).getByRole("radio", { name: "Yes" }).getAttribute("aria-checked")).toBe("true");
    expect(screen.queryByText("No assessments yet")).toBeNull();
  });

  it("does not label nonempty history as empty when a questionnaire definition is missing", () => {
    mount([], ad8Rows);
    expect(screen.queryByText("No assessments yet")).toBeNull();
    expect(screen.queryByRole("button", { name: "Take your first questionnaire" })).toBeNull();
  });
});

describe("assessment empty-history read matrix", () => {
  afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.clearAllMocks(); localStorage.clear(); sessionStorage.clear(); });
  it("retains a notification-launched reminder through Leave form and reopening the notification", async () => {
    vi.spyOn(api, "createAssessment").mockResolvedValue({ ...ad8Rows[0], questionnaire_key: "phq9" });
    const write = vi.spyOn(api, "createEvent").mockRejectedValueOnce(new NetworkError()).mockResolvedValue({ id: "reminder" } as Awaited<ReturnType<typeof api.createEvent>>);
    mount([available], [], "/assessments/mem_self?take=phq9");
    fireEvent.click(await screen.findByRole("radio", { name: "Yes" }));
    fireEvent.click(screen.getByRole("button", { name: "Save assessment" }));
    fireEvent.click(await screen.findByRole("button", { name: /Every 3 months/ }));
    await screen.findByRole("button", { name: "Retry" });
    fireEvent.click(screen.getByRole("button", { name: "Close" }));
    fireEvent.click(await screen.findByRole("button", { name: "Leave form" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(screen.getByTestId("location").textContent).toBe("/assessments/mem_self");
    act(() => navigate("?take=phq9"));
    fireEvent.click(await screen.findByRole("button", { name: "Retry" }));
    await waitFor(() => expect(write).toHaveBeenCalledTimes(2));
    expect(write.mock.calls[1]).toEqual(write.mock.calls[0]);
  });
  const states = ["first-pending", "first-failed", "known", "refresh-failed"] as const;
  const cases = states.flatMap((catalogState) => states.map((historyState) => ({ catalogState, historyState })));
  const known = (state: string) => state === "known" || state === "refresh-failed";

  it.each(cases)("requires both reads known: catalogue=$catalogState history=$historyState", async ({ catalogState, historyState }) => {
    const catalog: QuestionnaireCatalog = {
      questionnaires: [],
      crisis_resources: { country: null, emergency_hint: "Synthetic guidance.", fallback_url: "https://example.test/help", lines: [] },
    };
    vi.spyOn(api, "getQuestionnaireCatalog").mockImplementation(() => catalogState === "first-pending"
      ? new Promise(() => {}) : catalogState.endsWith("failed") ? Promise.reject(new Error("Catalogue unavailable")) : Promise.resolve(catalog));
    vi.spyOn(api, "listAssessments").mockImplementation(() => historyState === "first-pending"
      ? new Promise(() => {}) : historyState.endsWith("failed") ? Promise.reject(new Error("History unavailable")) : Promise.resolve([]));
    const qc = mount([], [], "/assessments/mem_self", { catalogLoaded: known(catalogState), historyLoaded: known(historyState) });
    try {
      await act(async () => {
        if (catalogState === "refresh-failed") await qc.refetchQueries({ queryKey: ["questionnaire-catalog", "fam_demo"] });
        if (historyState === "refresh-failed") await qc.refetchQueries({ queryKey: ["assessments", "fam_demo", "mem_self"] });
      });
      const catalogMessage = "We can't tell you about questionnaires yet — this didn't load. Nothing has been lost.";
      const historyMessage = "We can't tell you about this person's assessments yet — this didn't load. Nothing has been lost.";
      if (catalogState.endsWith("failed")) await screen.findByText(catalogMessage);
      if (historyState === "refresh-failed" || (known(catalogState) && historyState === "first-failed")) await screen.findByText(historyMessage);
      if (known(catalogState) && known(historyState)) expect(await screen.findByText("No assessments yet")).toBeTruthy();
      else {
        if (catalogState === "first-pending" || (known(catalogState) && historyState === "first-pending")) await screen.findByRole("status", { name: "Loading" });
        expect(screen.queryByText("No assessments yet")).toBeNull();
        expect(screen.queryByRole("button", { name: "Take your first questionnaire" })).toBeNull();
      }
    } finally {
      cleanup();
      qc.clear();
    }
  });
});

describe("two results from one day", () => {
  afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.clearAllMocks(); localStorage.clear(); });
  it("ends the score chart on the last recorded one", async () => {
    // Newest first, as the server lists them.
    mount([available], [1, 0].map((score) => ({ ...ad8Rows[0], id: `score_${score}`, questionnaire_key: "phq9", score })));
    const chart = await screen.findByRole("img", { name: /PHQ-9/ });
    const heights = [...chart.querySelectorAll("circle")].map((point) => Number(point.getAttribute("cy")));
    // A higher score is drawn higher, at a smaller cy.
    expect(heights).toHaveLength(2);
    expect(heights[1]).toBeLessThan(heights[0]);
  });
});

describe("per-question trend source notices", () => {
  afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.clearAllMocks(); localStorage.clear(); });
  it("keeps the required AD8 notice with the displayed item text", async () => {
    mount([ad8], ad8Rows);
    expect(await screen.findByText("AD8", { selector: "p" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: /^Take$/ })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "History (2)" }));
    expect(screen.getAllByText("Low risk").length).toBeGreaterThan(0);
    fireEvent.click(await screen.findByRole("button", { name: "Per-question trend" }));
    expect(screen.getByText("Example item about daily memory")).toBeTruthy();
    expect(screen.getByText(`Source: ${attribution}`)).toBeTruthy();
  });
});

describe("unavailable questionnaires", () => {
  afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.clearAllMocks(); localStorage.clear(); });

  it.each(["ad8", "unknown-questionnaire", ""])("announces an unavailable or unknown take link once and consumes only its take parameter (%s)", async (key) => {
    mount([ad8], ad8Rows, `/assessments/mem_self?take=${key}&context=reminder`);
    await waitFor(() => expect(toast.error).toHaveBeenCalledExactlyOnceWith("This questionnaire isn't available for new assessments."));
    await waitFor(() => expect(screen.getByTestId("location").textContent).toBe("/assessments/mem_self?context=reminder"));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.queryByText("Example item about daily memory")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "History (2)" }));
    expect(toast.error).toHaveBeenCalledTimes(1);
  });

  it.each([
    ["viewer", false, true, false],
    ["viewer", false, true, true],
    ["viewer", false, false, false],
    ["owner", true, true, false],
    ["owner", true, true, true],
    ["owner", true, false, false],
  ] as const)("silently consumes a nonwriter take link (role=%s demo=%s catalog=%s available=%s)", async (role, isDemo, catalogLoaded, available) => {
    vi.spyOn(api, "getQuestionnaireCatalog").mockReturnValue(new Promise(() => {}));
    mount([{ ...ad8, available_for_new: available }], ad8Rows, "/assessments/mem_self?take=ad8&context=reminder", { role, isDemo, catalogLoaded });
    await waitFor(() => expect(screen.getByTestId("location").textContent).toBe("/assessments/mem_self?context=reminder"));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(toast.error).not.toHaveBeenCalled();
    expect(toast.success).not.toHaveBeenCalled();
  });

  it("opens an available take link for the requested instrument without a notice", async () => {
    mount([ad8, available], ad8Rows, "/assessments/mem_self?take=phq9&context=reminder");
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByRole("heading", { name: "Available PHQ-9" })).toBeTruthy();
    expect(within(dialog).getByRole("radiogroup", { name: /Example item about daily memory/ })).toBeTruthy();
    expect(screen.getByTestId("location").textContent).toBe("/assessments/mem_self?take=phq9&context=reminder");
    expect(toast.error).not.toHaveBeenCalled();
    fireEvent.keyDown(document, { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(screen.getByTestId("location").textContent).toBe("/assessments/mem_self?context=reminder");
  });

  it.each(["phq9", "ad8"])("leaves a writer's take link pending until the catalog identifies the instrument (%s)", async (key) => {
    let resolve!: (catalog: Awaited<ReturnType<typeof api.getQuestionnaireCatalog>>) => void;
    const pending = new Promise<Awaited<ReturnType<typeof api.getQuestionnaireCatalog>>>((done) => { resolve = done; });
    vi.spyOn(api, "getQuestionnaireCatalog").mockReturnValue(pending);
    mount([], ad8Rows, `/assessments/mem_self?take=${key}&context=reminder`, { catalogLoaded: false });
    expect(screen.getByTestId("location").textContent).toBe(`/assessments/mem_self?take=${key}&context=reminder`);
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(toast.error).not.toHaveBeenCalled();
    expect(toast.success).not.toHaveBeenCalled();

    await act(async () => { resolve({
      questionnaires: [{ ...ad8, available_for_new: false }, { ...available, available_for_new: true }],
      crisis_resources: { country: null, emergency_hint: "Emergency help.", fallback_url: "https://findahelpline.com", lines: [] },
    }); });
    if (key === "phq9") {
      const dialog = await screen.findByRole("dialog");
      expect(within(dialog).getByRole("heading", { name: "Available PHQ-9" })).toBeTruthy();
      expect(within(dialog).getByRole("radiogroup", { name: /Example item about daily memory/ })).toBeTruthy();
      expect(screen.getByTestId("location").textContent).toBe("/assessments/mem_self?take=phq9&context=reminder");
      expect(toast.error).not.toHaveBeenCalled();
    } else {
      await waitFor(() => expect(toast.error).toHaveBeenCalledExactlyOnceWith("This questionnaire isn't available for new assessments."));
      await waitFor(() => expect(screen.getByTestId("location").textContent).toBe("/assessments/mem_self?context=reminder"));
      expect(screen.queryByRole("dialog")).toBeNull();
    }
    expect(toast.success).not.toHaveBeenCalled();
  });

  it("consumes each unavailable take link that arrives on an already-open page", async () => {
    mount([ad8], ad8Rows);
    expect(toast.error).not.toHaveBeenCalled();
    act(() => navigate("?take=ad8&context=reminder"));
    await waitFor(() => expect(toast.error).toHaveBeenCalledExactlyOnceWith("This questionnaire isn't available for new assessments."));
    expect(screen.getByTestId("location").textContent).toBe("/assessments/mem_self?context=reminder");

    act(() => navigate("?take=ad8&context=reminder"));
    await waitFor(() => expect(toast.error).toHaveBeenCalledTimes(2));
    expect(vi.mocked(toast.error).mock.calls[1]).toEqual(["This questionnaire isn't available for new assessments."]);
    expect(screen.getByTestId("location").textContent).toBe("/assessments/mem_self?context=reminder");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(toast.success).not.toHaveBeenCalled();
  });

  it("keeps the linked questionnaire and its answers when a catalog refetch fails", async () => {
    vi.spyOn(api, "getQuestionnaireCatalog").mockRejectedValue(new Error("Catalog unavailable"));
    const qc = mount([ad8, available], ad8Rows, "/assessments/mem_self?take=phq9&context=reminder");
    const dialog = await screen.findByRole("dialog");
    fireEvent.click(within(dialog).getByRole("radio", { name: "Yes" }));
    expect(within(dialog).getByRole("radio", { name: "Yes" }).getAttribute("aria-checked")).toBe("true");

    await act(async () => {
      await qc.refetchQueries({ queryKey: ["questionnaire-catalog", "fam_demo"] });
      await tick();
    });
    expect(qc.getQueryState(["questionnaire-catalog", "fam_demo"])?.status).toBe("error");
    const retainedDialog = screen.getByRole("dialog");
    expect(within(retainedDialog).getByRole("heading", { name: "Available PHQ-9" })).toBeTruthy();
    expect(within(retainedDialog).getByRole("radio", { name: "Yes" }).getAttribute("aria-checked")).toBe("true");
    expect(screen.getByTestId("location").textContent).toBe("/assessments/mem_self?take=phq9&context=reminder");
    expect(toast.error).not.toHaveBeenCalled();
    expect(toast.success).not.toHaveBeenCalled();

    // The retained definition also rules out a new link to a disabled instrument.
    act(() => navigate("?take=ad8&context=reminder"));
    await waitFor(() => expect(toast.error).toHaveBeenCalledExactlyOnceWith("This questionnaire isn't available for new assessments."));
    expect(screen.getByTestId("location").textContent).toBe("/assessments/mem_self?context=reminder");
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it.each([
    ["an unanswered", new NetworkError(), /couldn't confirm/],
    ["a refused", new ApiError(422, "Check the fictional answers", undefined, true), "Check the highlighted details and try again."],
  ])("retries %s assessment Undo with the same create key", async (_, failure, copy) => {
    vi.spyOn(api, "deleteAssessment").mockResolvedValue(undefined);
    const restore = vi.spyOn(api, "createAssessment").mockRejectedValueOnce(failure).mockResolvedValue(ad8Rows[0]);
    mount([{ ...ad8, available_for_new: true }], ad8Rows);
    fireEvent.click(await screen.findByRole("button", { name: "History (2)" }));
    fireEvent.click(screen.getAllByRole("button", { name: /^Delete AD8 from/ })[0]);
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Assessment removed", expect.anything()));
    const options = vi.mocked(toast.success).mock.calls.find(([message]) => message === "Assessment removed")?.[1];
    const undo = (options?.action as Action).onClick;
    const undoToast = render(<button onClick={undo}>Undo synthetic take</button>);
    fireEvent.click(within(undoToast.container).getByRole("button", { name: "Undo synthetic take" }));
    undoToast.unmount();
    const message = await screen.findByText(copy);
    fireEvent.click(within(message.closest('[role="alert"]')!.parentElement!).getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(restore).toHaveBeenCalledTimes(2));
    const first = restore.mock.calls[0][2]?.idempotencyKey;
    expect(first).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
    expect(restore.mock.calls[1][2]?.idempotencyKey).toBe(first);
    // The restored take keeps its place among the results of its day.
    expect(restore.mock.calls[1][1].recorded_at).toBe(ad8Rows[0].created_at);
  });

  it.each([false, true])("offers Undo only when the deleted questionnaire is available (%s)", async (available) => {
    const del = vi.spyOn(api, "deleteAssessment").mockResolvedValue(undefined);
    mount([{ ...ad8, available_for_new: available }], ad8Rows);
    fireEvent.click(await screen.findByRole("button", { name: "History (2)" }));
    fireEvent.click(screen.getAllByRole("button", { name: /^Delete AD8 from/ })[0]);
    const datedDescription = `This will remove the AD8 taken on ${formatDate(ad8Rows[0].taken_on)}.`;
    if (!available) {
      expect(screen.getByText(`${datedDescription} AD8 can't be taken again right now, so this can't be restored.`)).toBeTruthy();
    } else {
      expect(screen.getByText(datedDescription)).toBeTruthy();
      expect(screen.queryByText("AD8 can't be taken again right now, so this can't be restored.")).toBeNull();
    }
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(del).toHaveBeenCalledExactlyOnceWith("fam_demo", ad8Rows[0].id));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Assessment removed", expect.anything()));
    const options = vi.mocked(toast.success).mock.calls.find(([message]) => message === "Assessment removed")?.[1];
    if (available) expect(options).toMatchObject({ action: { label: "Undo", onClick: expect.any(Function) } });
    else expect(options).not.toHaveProperty("action");
  });

  it.each([false, true])("keeps date and note corrections without a retake instruction when unavailable (%s)", async (available) => {
    const update = vi.spyOn(api, "updateAssessment").mockResolvedValue(ad8Rows[0]);
    mount([{ ...ad8, available_for_new: available }], ad8Rows);
    fireEvent.click(await screen.findByRole("button", { name: "History (2)" }));
    fireEvent.click(screen.getAllByRole("button", { name: /^Edit AD8 from/ })[0]);
    expect(screen.getByRole("dialog")).toBeTruthy();
    if (available) expect(screen.getByText(/retake the questionnaire to record different answers/)).toBeTruthy();
    else expect(screen.queryByText(/retake the questionnaire to record different answers/)).toBeNull();
    fireEvent.change(screen.getByLabelText("Date"), { target: { value: "2026-10-08" } });
    fireEvent.change(screen.getByLabelText("Notes (optional)"), { target: { value: "Corrected date" } });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(update).toHaveBeenCalledExactlyOnceWith("fam_demo", ad8Rows[0].id, { taken_on: "2026-10-08", notes: "Corrected date" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });
});

it("reads the complete account check-in day with aware bounds", async () => {
  setUserTimeZone("Asia/Kathmandu");
  vi.useFakeTimers({toFake: ["Date"]}); vi.setSystemTime(new Date("2026-10-16T12:00:00Z"));
  const urls: URL[] = [];
  vi.spyOn(globalThis, "fetch").mockImplementation(async input => {
    const u = new URL(String(input), "http://localhost"); urls.push(u);
    return u.pathname.endsWith("/measurements") ? json([]) : new Promise<Response>(() => {});
  });
  try {
    const client = mount();
    void client.invalidateQueries({queryKey: ["measurements"]});
    await waitFor(() => expect(urls.some(u => u.searchParams.get("start") === "2026-10-15T18:15:00.000Z" && u.searchParams.get("end") === "2026-10-16T18:15:00.000Z" && u.searchParams.get("tz") === "Asia/Kathmandu")).toBe(true));
  } finally {cleanup(); setUserTimeZone(undefined); vi.useRealTimers(); vi.restoreAllMocks();}
});

beforeEach(() => setUserTimeZone("UTC"));
afterEach(() => setUserTimeZone(undefined));
