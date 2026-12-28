import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { api } from "@/lib/api";
import type { Assessment, Member } from "@/lib/types";
import { AssessmentsCard } from "./AssessmentsCard";

vi.mock("@/providers/AuthProvider", () => ({ useAuth: () => ({ user: { id: "u1" } }) }));
vi.mock("@/components/WriteGate", () => ({ WriteGate: ({ children }: { children: ReactNode }) => <>{children}</> }));

const member = { id: "mem_fixture", display_name: "Robin", is_self: false } as Member;
const catalog = {
  questionnaires: [],
  crisis_resources: { country: null, emergency_hint: "Synthetic guidance.", fallback_url: "https://example.test/help", lines: [] },
};
const message = "We can't tell you about questionnaires yet — this didn't load. Nothing has been lost.";
const row: Assessment = {
  id: "assessment_fixture", member_id: member.id, questionnaire_key: "fixture", taken_on: "2026-10-10",
  score: 1, max_score: 1, interpretation: "Recorded", severity: "none", band_severity: "none",
  flags: [], answers: { q1: 1 }, notes: null, created_at: "2026-10-10T09:00:00Z",
};

function mount(rows: Assessment[] = [], cached = false, historyCached = true, questionnaires: object[] = []) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity, gcTime: Infinity } } });
  if (historyCached) qc.setQueryData(["assessments", "fam_fixture", member.id], rows);
  if (cached) qc.setQueryData(["questionnaire-catalog", "fam_fixture"], { ...catalog, questionnaires });
  render(<QueryClientProvider client={qc}><MemoryRouter>
    <AssessmentsCard familyId="fam_fixture" member={member} />
  </MemoryRouter></QueryClientProvider>);
  return qc;
}

describe("AssessmentsCard catalogue reads", () => {
  afterEach(() => { cleanup(); vi.restoreAllMocks(); sessionStorage.clear(); });

  it("shows the first catalogue error instead of an empty invitation and clears it after Retry succeeds", async () => {
    let resolve!: (value: typeof catalog) => void;
    const retry = new Promise<typeof catalog>((done) => { resolve = done; });
    vi.spyOn(api, "getQuestionnaireCatalog").mockRejectedValueOnce(new Error("Catalogue unavailable")).mockReturnValueOnce(retry);
    mount();
    expect((await screen.findByRole("alert")).textContent).toBe(message);
    expect(screen.queryByText(/No assessments yet/)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    await screen.findByText("Checking questionnaires…");
    expect(screen.queryByText(message)).toBeNull();
    expect(screen.queryByText(/No assessments yet/)).toBeNull();
    await act(async () => { resolve(catalog); });
    expect(await screen.findByText(/No assessments yet/)).toBeTruthy();
    expect(screen.queryByText(message)).toBeNull();
  });

  it("keeps assessment history after a cached catalogue refresh fails", async () => {
    const read = vi.spyOn(api, "getQuestionnaireCatalog").mockRejectedValue(new Error("Catalogue unavailable"));
    const qc = mount([row], true);
    expect(await screen.findByText("fixture")).toBeTruthy();
    await act(async () => { await qc.refetchQueries({ queryKey: ["questionnaire-catalog", "fam_fixture"] }); });
    expect(qc.getQueryState(["questionnaire-catalog", "fam_fixture"])?.status).toBe("error");
    expect((await screen.findByRole("alert")).textContent).toBe(message);
    expect(screen.getByText("fixture")).toBeTruthy();
    expect(screen.getByText("Recorded")).toBeTruthy();
    expect(screen.queryByText(/No assessments yet/)).toBeNull();
    read.mockResolvedValue(catalog);
    fireEvent.click(screen.getByRole("button", { name: "Try again", description: message }));
    await waitFor(() => expect(screen.queryByText(message)).toBeNull());
    expect(screen.getByText("Recorded")).toBeTruthy();
  });

  it("shows both refresh errors alongside retained history and retries each read", async () => {
    const catalogRead = vi.spyOn(api, "getQuestionnaireCatalog").mockRejectedValue(new Error("Catalogue unavailable"));
    const historyRead = vi.spyOn(api, "listAssessments").mockRejectedValue(new Error("History unavailable"));
    const qc = mount([row], true);
    await act(async () => {
      await qc.refetchQueries({ queryKey: ["questionnaire-catalog", "fam_fixture"] });
      await qc.refetchQueries({ queryKey: ["assessments", "fam_fixture", member.id] });
    });
    const historyMessage = "We can't tell you about this person's assessments yet — this didn't load. Nothing has been lost.";
    // "Web uses one stable alert text node"; the styled sentence is inside it.
    expect((await screen.findByText(message)).closest('[role="alert"]')?.textContent).toBe(message);
    // "Web uses one stable alert text node"; the styled sentence is inside it.
    expect((await screen.findByText(historyMessage)).closest('[role="alert"]')?.textContent).toBe(historyMessage);
    expect(screen.getByText("Recorded")).toBeTruthy();
    expect(screen.queryByText(/No assessments yet/)).toBeNull();
    catalogRead.mockResolvedValue(catalog);
    fireEvent.click(screen.getByRole("button", { name: "Try again", description: message }));
    await waitFor(() => expect(screen.queryByText(message)).toBeNull());
    expect(screen.getByText(historyMessage)).toBeTruthy();
    historyRead.mockResolvedValue([row]);
    fireEvent.click(screen.getByRole("button", { name: "Try again", description: historyMessage }));
    await waitFor(() => expect(screen.queryByText(historyMessage)).toBeNull());
    expect(screen.getByText("Recorded")).toBeTruthy();
  });
});

it("shows results but no way to take a questionnaire when canTake is false", async () => {
  const qc = new QueryClient();
  qc.setQueryData(["questionnaire-catalog", "fam_fixture"], catalog);
  qc.setQueryData(["assessments", "fam_fixture", member.id], [row]);
  render(<QueryClientProvider client={qc}><MemoryRouter>
    <AssessmentsCard familyId="fam_fixture" member={member} canTake={false} />
  </MemoryRouter></QueryClientProvider>);
  expect(await screen.findByText("Recorded")).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Take" })).toBeNull();
  cleanup();
});

/** TWIN: iOS AssessmentPersonWarningTests. */
describe("AssessmentsCard warnings", () => {
  afterEach(() => { cleanup(); vi.restoreAllMocks(); sessionStorage.clear(); });
  const flag = { question_id: "q1", severity: "severe" as const, label: "Fixture warning", advice: "Fixture advice", crisis: true };

  it("shows the warning and where to get help for a flagged answer below the severe total", async () => {
    mount([{ ...row, severity: "severe", band_severity: "minimal", flags: [flag] }], true);
    expect(await screen.findByText("Fixture warning")).toBeTruthy();
    expect(screen.getByText("Fixture advice")).toBeTruthy();
    expect(screen.getByRole("region", { name: "Where to get help" }).textContent).toContain("Synthetic guidance.");
  });

  it("shows where to get help for a severe total with no flagged answer", async () => {
    mount([{ ...row, severity: "severe", band_severity: "severe" }], true);
    expect(await screen.findByRole("region", { name: "Where to get help" })).toBeTruthy();
    expect(screen.queryByRole("list", { name: "What stood out in your answers" })).toBeNull();
  });

  it("shows a severe breathlessness score with its own advice, not crisis lines", async () => {
    const mrc = { key: "mrc", short_name: "MRC", category: "respiratory",
      bands: [{ min: 5, max: 5, label: "Grade 5", severity: "severe", advice: "Fixture doctor advice" }] };
    mount([{ ...row, questionnaire_key: "mrc", score: 5, max_score: 5, severity: "severe", band_severity: "severe" }], true, true, [mrc]);
    expect(await screen.findByText("Fixture doctor advice")).toBeTruthy();
    expect(screen.queryByText("Where to get help")).toBeNull();
  });

  it("warns only about the latest result of a questionnaire", async () => {
    mount([row, { ...row, id: "older", severity: "severe", band_severity: "severe", flags: [flag] }], true);
    expect(await screen.findByText("Recorded")).toBeTruthy();
    expect(screen.queryByText("Fixture warning")).toBeNull();
    expect(screen.queryByText("Where to get help")).toBeNull();
  });
});

describe("AssessmentsCard empty-history read matrix", () => {
  afterEach(() => { cleanup(); vi.restoreAllMocks(); sessionStorage.clear(); });
  const states = ["first-pending", "first-failed", "known", "refresh-failed"] as const;
  const cases = states.flatMap((catalogState) => states.map((historyState) => ({ catalogState, historyState })));
  const known = (state: string) => state === "known" || state === "refresh-failed";

  it.each(cases)("requires both reads known: catalogue=$catalogState history=$historyState", async ({ catalogState, historyState }) => {
    vi.spyOn(api, "getQuestionnaireCatalog").mockImplementation(() => catalogState === "first-pending"
      ? new Promise(() => {}) : catalogState.endsWith("failed") ? Promise.reject(new Error("Catalogue unavailable")) : Promise.resolve(catalog));
    vi.spyOn(api, "listAssessments").mockImplementation(() => historyState === "first-pending"
      ? new Promise(() => {}) : historyState.endsWith("failed") ? Promise.reject(new Error("History unavailable")) : Promise.resolve([]));
    const qc = mount([], known(catalogState), known(historyState));
    try {
      await act(async () => {
        if (catalogState === "refresh-failed") await qc.refetchQueries({ queryKey: ["questionnaire-catalog", "fam_fixture"] });
        if (historyState === "refresh-failed") await qc.refetchQueries({ queryKey: ["assessments", "fam_fixture", member.id] });
      });
      const historyMessage = "We can't tell you about this person's assessments yet — this didn't load. Nothing has been lost.";
      if (catalogState.endsWith("failed")) await screen.findByText(message);
      if (historyState === "refresh-failed" || (known(catalogState) && historyState === "first-failed")) await screen.findByText(historyMessage);
      if (known(catalogState) && known(historyState)) expect(await screen.findByText(/No assessments yet/)).toBeTruthy();
      else {
        if (catalogState === "first-pending") await screen.findByText("Checking questionnaires…");
        else if (known(catalogState) && historyState === "first-pending") await screen.findByText("Checking this person's assessments…");
        expect(screen.queryByText(/No assessments yet/)).toBeNull();
      }
    } finally {
      cleanup();
      qc.clear();
    }
  });
});
