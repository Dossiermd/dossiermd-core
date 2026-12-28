import { useState } from "react";
import { onlineManager, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { api, ApiError, NetworkError, LOCAL_PHI_CLEARED_EVENT } from "@/lib/api";
import { createQueryClient } from "@/lib/queryClient";
import type { Assessment, QuestionnaireCatalog } from "@/lib/types";
import { TakeAssessmentDialog } from "./TakeAssessmentDialog";

vi.mock("@/providers/AuthProvider", () => ({ useAuth: () => ({ user: { id: "user_fixture" } }) }));

const definition: QuestionnaireCatalog["questionnaires"][number] = {
  key: "fixture", name: "Fixture questionnaire", short_name: "Fixture", category: "general",
  available_for_new: true, description: "Synthetic questionnaire.", instructions: "Choose an answer.",
  disclaimer: "Synthetic screening aid.", citation: "Fixture", higher_is_worse: true,
  sex: null, min_age: null, max_age: null, max_score: 1, item_flags: [],
  questions: [{ id: "q1", text: "Example question", input: "options", count_min: 0, count_max: 0,
    options: [{ label: "No", value: 0 }, { label: "Yes", value: 1 }] }],
  bands: [{ min: 0, max: 1, label: "Recorded", severity: "none", advice: null }],
};
const catalog = {
  questionnaires: [definition],
  crisis_resources: { country: null, emergency_hint: "Synthetic guidance.", fallback_url: "https://example.test/help", lines: [] },
};
const message = "We can't tell you about questionnaires yet — this didn't load. Nothing has been lost.";
const savedAssessment: Assessment = {
  id: "assessment_fixture", member_id: "mem_fixture", questionnaire_key: "fixture",
  taken_on: "2026-10-13", answers: { q1: 1 }, score: 1, max_score: 1,
  interpretation: "Recorded", severity: "none", flags: [], notes: null,
  created_at: "2026-10-13T09:00:00Z",
};

function mount(defaultKey?: string, cached = false) {
  const qc = createQueryClient();
  if (cached) qc.setQueryData(["questionnaire-catalog", "fam_fixture"], catalog);
  render(<QueryClientProvider client={qc}>
    <TakeAssessmentDialog familyId="fam_fixture" memberId="mem_fixture" memberName="Robin" defaultKey={defaultKey} open onOpenChange={() => {}} />
  </QueryClientProvider>);
  return qc;
}

describe("TakeAssessmentDialog catalogue reads", () => {
  afterEach(() => { cleanup(); vi.restoreAllMocks(); sessionStorage.clear(); });

  // TWIN: Android AssessmentWriteRetryTest / iOS AssessmentLauncherTests.
  it.each([false, true])("retained launcher applies a new selection only without an unresolved attempt (unresolved=%s)", async unresolved => {
    const second = { ...definition, key: "second", name: "Second questionnaire", short_name: "Second",
      questions: [{ ...definition.questions[0], id: "q2", text: "Second question" }] };
    const qc = createQueryClient();
    qc.setQueryData(["questionnaire-catalog", "fam_fixture"], { ...catalog, questionnaires: [definition, second] });
    const write = vi.spyOn(api, "createAssessment");
    if (unresolved) write.mockRejectedValueOnce(new NetworkError());
    write.mockResolvedValue(savedAssessment);
    function Launcher() {
      const [open, setOpen] = useState(false);
      const [selected, setSelected] = useState<string>();
      return <><button onClick={() => { setSelected("fixture"); setOpen(true); }}>Take first</button>
        <button onClick={() => { setSelected("second"); setOpen(true); }}>Take second</button>
        <TakeAssessmentDialog familyId="fam_fixture" memberId="mem_fixture" memberName="Robin"
          defaultKey={selected} open={open} onOpenChange={setOpen} /></>;
    }
    render(<QueryClientProvider client={qc}><Launcher /></QueryClientProvider>);
    fireEvent.click(screen.getByRole("button", { name: "Take first" }));
    fireEvent.click(await screen.findByRole("radio", { name: "Yes" }));
    if (unresolved) {
      fireEvent.click(screen.getByRole("button", { name: "Save assessment" }));
      await screen.findByRole("button", { name: "Retry" });
    }
    fireEvent.click(screen.getByRole("button", { name: "Close" }));
    fireEvent.click(await screen.findByRole("button", { name: unresolved ? "Leave form" : "Discard" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    fireEvent.click(screen.getByRole("button", { name: "Take second" }));
    if (unresolved) {
      await screen.findByRole("button", { name: "Retry" });
      expect(screen.queryByText(/Second question$/)).toBeNull();
      expect(screen.getByRole("radio", { name: "Yes" }).matches(":disabled")).toBe(true);
      fireEvent.click(screen.getByRole("button", { name: "Retry" }));
      await waitFor(() => expect(write).toHaveBeenCalledTimes(2));
      expect(write.mock.calls[1]).toEqual(write.mock.calls[0]);
    } else {
      expect(await screen.findByText(/Second question$/)).toBeTruthy();
      expect(screen.getByRole("button", { name: "Save assessment" })).toHaveProperty("disabled", true);
      fireEvent.click(screen.getByRole("radio", { name: "Yes" }));
      fireEvent.click(screen.getByRole("button", { name: "Save assessment" }));
      await waitFor(() => expect(write).toHaveBeenCalledTimes(1));
      expect(write.mock.calls[0][1]).toMatchObject({ questionnaire_key: "second", answers: { q2: 1 } });
    }
    qc.clear();
  });

  it.each(["member", "teardown"])("ignores a held assessment response after a %s boundary", async (boundary) => {
    let release!: (value: Assessment) => void;
    vi.spyOn(api, "createAssessment").mockReturnValue(new Promise((resolve) => { release = resolve; }));
    const qc = createQueryClient();
    qc.setQueryData(["questionnaire-catalog", "fam_fixture"], catalog);
    const ui = (memberId: string) => <QueryClientProvider client={qc}>
      <TakeAssessmentDialog familyId="fam_fixture" memberId={memberId} memberName={memberId} defaultKey="fixture" open />
    </QueryClientProvider>;
    const view = render(ui("mem_fixture"));
    fireEvent.click(await screen.findByRole("radio", { name: "Yes" }));
    fireEvent.click(screen.getByRole("button", { name: "Save assessment" }));
    await waitFor(() => expect(api.createAssessment).toHaveBeenCalledTimes(1));
    if (boundary === "member") view.rerender(ui("other_member"));
    else act(() => window.dispatchEvent(new Event(LOCAL_PHI_CLEARED_EVENT)));
    await act(async () => { release(savedAssessment); });
    expect(screen.queryByText("Track Fixture over time?")).toBeNull();
    expect(screen.getByRole("radio", { name: "Yes" }).getAttribute("aria-checked")).toBe("false");
    qc.clear();
  });

  it("starts a new reminder only after reviewing the parked attempt", async () => {
    vi.spyOn(api, "createAssessment").mockResolvedValue(savedAssessment);
    const write = vi.spyOn(api, "createEvent").mockRejectedValueOnce(new ApiError(409, "Spent", undefined, true))
      .mockResolvedValue({ id: "reminder" } as Awaited<ReturnType<typeof api.createEvent>>);
    mount("fixture", true);
    fireEvent.click(await screen.findByRole("radio", { name: "Yes" }));
    fireEvent.click(screen.getByRole("button", { name: "Save assessment" }));
    fireEvent.click(await screen.findByRole("button", { name: /Every 3 months/ }));
    await screen.findByRole("alert");
    expect(screen.getByRole("button", { name: /Every 3 months/ })).toHaveProperty("disabled", true);
    fireEvent.click(screen.getByRole("button", { name: "Start a new entry" }));
    expect(screen.getByText(/Starting again could create a duplicate/)).toBeTruthy();
    expect(write).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole("button", { name: "Start new entry" }));
    expect(write).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole("button", { name: /Every 3 months/ }));
    await waitFor(() => expect(write).toHaveBeenCalledTimes(2));
    expect(write.mock.calls[1][2]?.idempotencyKey).not.toBe(write.mock.calls[0][2]?.idempotencyKey);
  });

  it.each(["Escape", "X", "outside", "No thanks"])("blocks %s during a held retake write and restores dismissal on failure", async (route) => {
    vi.spyOn(api, "createAssessment").mockResolvedValue(savedAssessment);
    let reject!: (error: Error) => void;
    const write = vi.spyOn(api, "createEvent").mockReturnValue(new Promise((_, fail) => { reject = fail; }));
    const changed = vi.fn();
    const qc = createQueryClient();
    qc.setQueryData(["questionnaire-catalog", "fam_fixture"], catalog);
    render(<QueryClientProvider client={qc}><TakeAssessmentDialog familyId="fam_fixture" memberId="mem_fixture" memberName="Robin" defaultKey="fixture" open onOpenChange={changed} /></QueryClientProvider>);
    const dialog = await screen.findByRole("dialog");
    fireEvent.click(within(dialog).getByRole("radio", { name: "Yes" }));
    fireEvent.click(within(dialog).getByRole("button", { name: "Save assessment" }));
    await screen.findByText("Track Fixture over time?");
    fireEvent.click(within(dialog).getByRole("button", { name: /Every 3 months/ }));
    await waitFor(() => expect(write).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(within(dialog).getByRole("button", { name: "No thanks" })).toHaveProperty("disabled", true));
    const dismiss = async () => {
      if (route === "Escape") fireEvent.keyDown(dialog, { key: "Escape" });
      else if (route === "outside") {
        await act(async () => {
          await new Promise((done) => setTimeout(done, 0));
          fireEvent.pointerDown(document.body, { button: 0, pointerType: "mouse" });
          fireEvent.click(document.body);
          await new Promise((done) => setTimeout(done, 0));
        });
      } else {
        const button = within(dialog).queryByRole("button", { name: route === "X" ? "Close" : route });
        if (button) fireEvent.click(button);
      }
    };
    await dismiss();
    expect(changed).not.toHaveBeenCalled();
    expect(within(dialog).queryByRole("button", { name: "Close" })).toBeNull();
    await act(async () => { reject(new NetworkError()); });
    await waitFor(() => expect(within(dialog).getByRole("button", { name: "No thanks" })).toHaveProperty("disabled", false));
    expect(within(dialog).getByRole("button", { name: "Close" })).toBeTruthy();
    await dismiss();
    expect(changed).not.toHaveBeenCalled();
    fireEvent.click(await screen.findByRole("button", { name: "Leave form" }));
    expect(changed).toHaveBeenCalledWith(false);
    qc.clear();
  });

  it("retries a failed retake reminder with the same key and request", async () => {
    vi.spyOn(api, "createAssessment").mockResolvedValue(savedAssessment);
    const write = vi.spyOn(api, "createEvent").mockRejectedValueOnce(new NetworkError()).mockResolvedValue({} as Awaited<ReturnType<typeof api.createEvent>>);
    const qc = mount("fixture", true);
    const dialog = await screen.findByRole("dialog");
    fireEvent.click(within(dialog).getByRole("radio", { name: "Yes" }));
    fireEvent.click(within(dialog).getByRole("button", { name: "Save assessment" }));
    await screen.findByText("Track Fixture over time?");
    fireEvent.click(within(dialog).getByRole("button", { name: /Every 3 months/ }));
    await waitFor(() => expect(write).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(within(dialog).getByRole("button", { name: "No thanks" })).toHaveProperty("disabled", false));
    expect(within(dialog).getByRole("button", { name: /Every 3 months/ })).toHaveProperty("disabled", true);
    fireEvent.click(within(dialog).getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(write).toHaveBeenCalledTimes(2));
    expect(write.mock.calls[0][2]?.idempotencyKey).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
    expect(write.mock.calls[1]).toEqual(write.mock.calls[0]);
    qc.clear();
  });

  it.each([false, true])("retains a lost reminder across leave and reopen (parked=%s)", async (parked) => {
    vi.spyOn(api, "createAssessment").mockResolvedValue(savedAssessment);
    const write = vi.spyOn(api, "createEvent").mockRejectedValueOnce(new NetworkError())
      .mockResolvedValue({ id: "event_fixture" } as Awaited<ReturnType<typeof api.createEvent>>);
    const qc = createQueryClient();
    qc.setQueryData(["questionnaire-catalog", "fam_fixture"], catalog);
    const view = render(<QueryClientProvider client={qc}>
      <TakeAssessmentDialog familyId="fam_fixture" memberId="mem_fixture" memberName="Robin" />
    </QueryClientProvider>);
    fireEvent.click(screen.getByRole("button", { name: "Take questionnaire" }));
    fireEvent.click(await screen.findByRole("button", { name: /Fixture questionnaire/ }));
    fireEvent.click(screen.getByRole("radio", { name: "Yes" }));
    fireEvent.click(screen.getByRole("button", { name: "Save assessment" }));
    fireEvent.click(await screen.findByRole("button", { name: /Every 3 months/ }));
    await screen.findByRole("button", { name: "Retry" });
    if (parked) {
      vi.spyOn(Date, "now").mockReturnValue(Date.now() + 6 * 86_400_000);
      fireEvent.click(screen.getByRole("button", { name: "Retry" }));
      await screen.findByText(/This attempt is too old to retry safely/);
      expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
    }
    fireEvent.click(screen.getByRole("button", { name: "No thanks" }));
    fireEvent.click(await screen.findByRole("button", { name: "Leave form" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    fireEvent.click(screen.getByRole("button", { name: "Take questionnaire" }));
    expect(await screen.findByText("Track Fixture over time?")).toBeTruthy();
    expect(screen.getByRole("button", { name: /Every 3 months/ })).toHaveProperty("disabled", true);
    expect(write).toHaveBeenCalledTimes(1);
    expect(api.createAssessment).toHaveBeenCalledTimes(1);
    if (parked) {
      expect(screen.getByText(/This attempt is too old to retry safely/)).toBeTruthy();
      expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
      fireEvent.click(screen.getByRole("button", { name: "Close" }));
      expect(await screen.findByRole("button", { name: "Leave form" })).toHaveProperty("disabled", false);
    } else {
      fireEvent.click(screen.getByRole("button", { name: "Retry" }));
      await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
      expect(write).toHaveBeenCalledTimes(2);
      expect(write.mock.calls[1]).toEqual(write.mock.calls[0]);
    }
    view.unmount(); qc.clear();
  });

  it.each(["member", "teardown"])("clears the retained reminder at a %s boundary", async (boundary) => {
    vi.spyOn(api, "createAssessment").mockResolvedValue(savedAssessment);
    const write = vi.spyOn(api, "createEvent").mockRejectedValue(new NetworkError());
    const qc = createQueryClient();
    qc.setQueryData(["questionnaire-catalog", "fam_fixture"], catalog);
    const ui = (memberId: string) => <QueryClientProvider client={qc}>
      <TakeAssessmentDialog familyId="fam_fixture" memberId={memberId} memberName="Robin" defaultKey="fixture" open />
    </QueryClientProvider>;
    const view = render(ui("mem_fixture"));
    fireEvent.click(await screen.findByRole("radio", { name: "Yes" }));
    fireEvent.click(screen.getByRole("button", { name: "Save assessment" }));
    fireEvent.click(await screen.findByRole("button", { name: /Every 3 months/ }));
    await screen.findByRole("button", { name: "Retry" });
    if (boundary === "member") view.rerender(ui("other_member"));
    else act(() => window.dispatchEvent(new Event(LOCAL_PHI_CLEARED_EVENT)));
    await waitFor(() => expect(screen.queryByRole("button", { name: "Retry" })).toBeNull());
    expect(screen.queryByText("Track Fixture over time?")).toBeNull();
    expect(screen.getByRole("radio", { name: "Yes" }).getAttribute("aria-checked")).toBe("false");
    expect(write).toHaveBeenCalledTimes(1);
    view.unmount(); qc.clear();
  });

  it("requires history review before a fresh questionnaire after a lost save", async () => {
    const other = { ...definition, key: "fixture_b", name: "Second questionnaire", short_name: "Second" };
    const receipts = new Map<string, Assessment>();
    const write = vi.spyOn(api, "createAssessment").mockImplementation(async (_, body, options) => {
      const key = options!.idempotencyKey!;
      if (write.mock.calls.length === 2) throw new ApiError(409, "Spent", undefined, true);
      const replay = receipts.get(key);
      if (replay) return replay;
      const result = { ...savedAssessment, ...body, id: key };
      receipts.set(key, result);
      if (receipts.size === 1) throw new NetworkError();
      return result;
    });
    const qc = createQueryClient();
    qc.setQueryData(["questionnaire-catalog", "fam_fixture"], { ...catalog, questionnaires: [definition, other] });
    render(<QueryClientProvider client={qc}><TakeAssessmentDialog familyId="fam_fixture" memberId="mem_fixture" memberName="Robin" open /></QueryClientProvider>);
    const dialog = await screen.findByRole("dialog");
    fireEvent.click(within(dialog).getByRole("button", { name: /Fixture questionnaire/ }));
    fireEvent.click(within(dialog).getByRole("radio", { name: "Yes" }));
    fireEvent.click(within(dialog).getByRole("button", { name: "Save assessment" }));
    await waitFor(() => expect(write).toHaveBeenCalledTimes(1));
    expect(within(dialog).getByRole("button", { name: "Back" })).toHaveProperty("disabled", true);
    fireEvent.click(await screen.findByRole("button", { name: "Retry" }));
    fireEvent.click(await screen.findByRole("button", { name: "Start a new entry" }));
    fireEvent.click(screen.getByRole("button", { name: "Start new entry" }));
    fireEvent.click(within(dialog).getByRole("button", { name: "Back" }));
    fireEvent.click(within(dialog).getByRole("button", { name: /Second questionnaire/ }));
    expect(within(dialog).getByRole("radio", { name: "Yes" }).getAttribute("aria-checked")).toBe("false");
    fireEvent.click(within(dialog).getByRole("radio", { name: "Yes" }));
    fireEvent.click(within(dialog).getByRole("button", { name: "Save assessment" }));
    await screen.findByText("Track Second over time?");
    expect(write.mock.calls[2][2]?.idempotencyKey).not.toBe(write.mock.calls[0][2]?.idempotencyKey);
    expect([...receipts.values()].map((result) => result.questionnaire_key)).toEqual(["fixture", "fixture_b"]);
    qc.clear();
  });

  it.each([404, 409])("drops a definitive %s key while keeping the same questionnaire answers", async (status) => {
    const write = vi.spyOn(api, "createAssessment").mockRejectedValueOnce(new ApiError(status, "Synthetic refusal", undefined, true)).mockResolvedValue(savedAssessment);
    mount("fixture", true);
    const dialog = await screen.findByRole("dialog");
    fireEvent.click(within(dialog).getByRole("radio", { name: "Yes" }));
    fireEvent.click(within(dialog).getByRole("button", { name: "Save assessment" }));
    await waitFor(() => expect(write).toHaveBeenCalledTimes(1));
    fireEvent.click(await screen.findByRole("button", { name: "Start a new entry" }));
    fireEvent.click(screen.getByRole("button", { name: "Start new entry" }));
    expect(write).toHaveBeenCalledTimes(1);
    expect(within(dialog).getByRole("radio", { name: "Yes" }).getAttribute("aria-checked")).toBe("true");
    fireEvent.click(within(dialog).getByRole("button", { name: "Save assessment" }));
    await screen.findByText("Track Fixture over time?");
    expect(write.mock.calls[1][1]).toEqual(write.mock.calls[0][1]);
    expect(write.mock.calls[1][2]?.idempotencyKey).not.toBe(write.mock.calls[0][2]?.idempotencyKey);
  });

  it("keeps one take key through a lost response and gives the next take a new key", async () => {
    const write = vi.spyOn(api, "createAssessment").mockRejectedValueOnce(new NetworkError()).mockResolvedValue(savedAssessment);
    const qc = mount("fixture", true);
    const dialog = await screen.findByRole("dialog");
    fireEvent.click(within(dialog).getByRole("radio", { name: "Yes" }));
    fireEvent.click(within(dialog).getByRole("button", { name: "Save assessment" }));
    await waitFor(() => expect(write).toHaveBeenCalledTimes(1));
    fireEvent.click(await screen.findByRole("button", { name: "Retry" }));
    await waitFor(() => expect(write).toHaveBeenCalledTimes(2));
    const first = write.mock.calls[0][2]?.idempotencyKey;
    expect(first).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
    expect(write.mock.calls[1][2]?.idempotencyKey).toBe(first);
    await screen.findByText("Track Fixture over time?");
    cleanup(); qc.clear();
    mount("fixture", true);
    const next = await screen.findByRole("dialog");
    fireEvent.click(within(next).getByRole("radio", { name: "Yes" }));
    fireEvent.click(within(next).getByRole("button", { name: "Save assessment" }));
    await waitFor(() => expect(write).toHaveBeenCalledTimes(3));
    expect(write.mock.calls[2][2]?.idempotencyKey).not.toBe(first);
  });

  it("locks the inputs during a held save, keeps help usable and restores the draft on failure", async () => {
    const mixed = { ...definition, questions: [...definition.questions,
      { id: "q2", text: "Synthetic count", input: "count", count_min: 0, count_max: 5, options: [] }],
      item_flags: [{ question_id: "q1", min_value: 1, severity: "severe", label: "Synthetic warning", advice: "Synthetic advice", crisis: true }] };
    let reject!: (error: Error) => void;
    vi.spyOn(api, "createAssessment").mockReturnValue(new Promise((_, fail) => { reject = fail; }));
    const qc = createQueryClient();
    qc.setQueryData(["questionnaire-catalog", "fam_fixture"], { ...catalog, questionnaires: [mixed] });
    render(<QueryClientProvider client={qc}><TakeAssessmentDialog familyId="fam_fixture" memberId="mem_fixture" memberName="Robin" defaultKey="fixture" open /></QueryClientProvider>);
    const dialog = await screen.findByRole("dialog");
    fireEvent.click(within(dialog).getByRole("radio", { name: "Yes" }));
    const count = within(dialog).getByRole("spinbutton", { name: "2. Synthetic count" });
    const notes = within(dialog).getByLabelText("Notes (optional)");
    const date = dialog.querySelector<HTMLInputElement>("#assessment-date input[type='date'], input#assessment-date")!;
    fireEvent.change(count, { target: { value: "3" } });
    fireEvent.change(notes, { target: { value: "Synthetic retained note" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Save assessment" }));
    await waitFor(() => expect(notes).toHaveProperty("disabled", true));
    expect(count).toHaveProperty("disabled", true);
    expect(date).toHaveProperty("disabled", true);
    for (const option of within(dialog).getAllByRole("radio")) {
      expect(option.closest("fieldset")).toHaveProperty("disabled", true);
      expect(option.closest("fieldset")?.getAttribute("role")).toBe("none");
    }
    expect(within(dialog).getByRole("link", { name: /findahelpline|Find.*helpline|help/i })).toBeTruthy();
    expect(within(dialog).getByRole("button", { name: /Save assessment/ }).querySelector(".animate-spin")).not.toBeNull();
    await act(async () => { reject(new NetworkError()); });
    await waitFor(() => expect(notes).toHaveProperty("disabled", true));
    expect(count).toHaveProperty("disabled", true);
    expect(date).toHaveProperty("disabled", true);
    expect(within(dialog).getByRole("button", { name: /Save assessment/ }).querySelector(".animate-spin")).toBeNull();
    const help = within(dialog).getByRole("link", { name: /findahelpline|Find.*helpline|help/i });
    expect(help.closest("fieldset[disabled], [aria-disabled=true]")).toBeNull();
    expect(help.getAttribute("href")).toBeTruthy();
    expect(count).toHaveProperty("value", "3");
    expect(notes).toHaveProperty("value", "Synthetic retained note");
    expect(within(dialog).getByRole("radio", { name: "Yes" }).getAttribute("aria-checked")).toBe("true");
  });

  it("ignores Escape and X during a held save, then permits dismissal after failure", async () => {
    let reject!: (error: Error) => void;
    vi.spyOn(api, "createAssessment").mockReturnValue(new Promise((_, fail) => { reject = fail; }));
    const changed = vi.fn();
    const qc = createQueryClient();
    qc.setQueryData(["questionnaire-catalog", "fam_fixture"], catalog);
    render(<QueryClientProvider client={qc}><TakeAssessmentDialog familyId="fam_fixture" memberId="mem_fixture" memberName="Robin" defaultKey="fixture" open onOpenChange={changed} /></QueryClientProvider>);
    const dialog = await screen.findByRole("dialog");
    fireEvent.click(within(dialog).getByRole("radio", { name: "Yes" }));
    fireEvent.click(within(dialog).getByRole("button", { name: "Save assessment" }));
    await waitFor(() => expect(within(dialog).getByLabelText("Notes (optional)")).toHaveProperty("disabled", true));
    fireEvent.keyDown(dialog, { key: "Escape" });
    const close = within(dialog).queryByRole("button", { name: "Close" });
    if (close) fireEvent.click(close);
    expect(screen.queryByRole("dialog", { name: "This save hasn't been confirmed. Leave this form?" })).toBeNull();
    expect(changed).not.toHaveBeenCalled();
    expect(close === null || (close as HTMLButtonElement).disabled).toBe(true);
    await act(async () => { reject(new NetworkError()); });
    await waitFor(() => expect(within(dialog).getByRole("button", { name: "Close" })).toBeTruthy());
    fireEvent.keyDown(dialog, { key: "Escape" });
    expect(await screen.findByRole("dialog", { name: "This save hasn't been confirmed. Leave this form?" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Keep editing" }));
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "This save hasn't been confirmed. Leave this form?" })).toBeNull());
    fireEvent.click(within(dialog).getByRole("button", { name: "Close" }));
    fireEvent.click(await screen.findByRole("button", { name: "Leave form" }));
    expect(changed).toHaveBeenCalledWith(false);
    qc.clear();
  });

  it("retains the frozen instrument when the catalogue changes after a lost save", async () => {
    const other = { ...definition, key: "fixture_b", name: "Second questionnaire", short_name: "Second" };
    const write = vi.spyOn(api, "createAssessment").mockRejectedValueOnce(new NetworkError()).mockResolvedValue(savedAssessment);
    const qc = mount("fixture", true);
    const dialog = await screen.findByRole("dialog");
    fireEvent.click(within(dialog).getByRole("radio", { name: "Yes" }));
    fireEvent.click(within(dialog).getByRole("button", { name: "Save assessment" }));
    await waitFor(() => expect(write).toHaveBeenCalledTimes(1));
    act(() => qc.setQueryData(["questionnaire-catalog", "fam_fixture"], { ...catalog, questionnaires: [{ ...definition, available_for_new: false }, other] }));
    expect(within(dialog).getByRole("radio", { name: "Yes" }).closest("fieldset")).toHaveProperty("disabled", true);
    fireEvent.click(await screen.findByRole("button", { name: "Retry" }));
    await screen.findByText("Track Fixture over time?");
    expect(write.mock.calls[1][2]?.idempotencyKey).toBe(write.mock.calls[0][2]?.idempotencyKey);
    qc.clear();
  });

  it("runs an offline first catalogue read with the app defaults and offers Retry", async () => {
    const read = vi.spyOn(api, "getQuestionnaireCatalog").mockRejectedValueOnce(new NetworkError()).mockResolvedValue(catalog);
    act(() => onlineManager.setOnline(false));
    const qc = mount();
    try {
      const dialog = await screen.findByRole("dialog", { name: "Take a questionnaire" });
      expect((await within(dialog).findByRole("alert")).textContent).toBe(message);
      expect(read).toHaveBeenCalledTimes(1);
      expect(qc.getQueryState(["questionnaire-catalog", "fam_fixture"])?.fetchStatus).toBe("idle");
      expect(within(dialog).queryByText(/No questionnaire matches/)).toBeNull();
      fireEvent.click(within(dialog).getByRole("button", { name: "Try again" }));
      expect(await within(dialog).findByRole("button", { name: /Fixture questionnaire/ })).toBeTruthy();
    } finally {
      qc.clear();
      act(() => onlineManager.setOnline(true));
    }
  });

  it("names the dialog during the first catalogue load", async () => {
    vi.spyOn(api, "getQuestionnaireCatalog").mockReturnValue(new Promise(() => {}));
    const qc = mount();
    expect(await screen.findByRole("dialog", { name: "Take a questionnaire" })).toBeTruthy();
    expect(screen.getByRole("status")).toBeTruthy();
    qc.clear();
  });

  it.each([undefined, "fixture"])("shows a recoverable first-read failure instead of a broken picker or form (key=%s)", async (defaultKey) => {
    let resolve!: (value: typeof catalog) => void;
    const retry = new Promise<typeof catalog>((done) => { resolve = done; });
    vi.spyOn(api, "getQuestionnaireCatalog").mockRejectedValueOnce(new Error("Catalogue unavailable")).mockReturnValueOnce(retry);
    mount(defaultKey);
    const dialog = await screen.findByRole("dialog");
    expect((await within(dialog).findByRole("alert")).textContent).toBe(message);
    expect(within(dialog).queryByRole("button", { name: /Fixture questionnaire/ })).toBeNull();
    expect(screen.queryByText(/No assessments yet/)).toBeNull();

    fireEvent.click(within(dialog).getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(within(dialog).getByRole("status")).toBeTruthy());
    expect(within(dialog).queryByText(message)).toBeNull();
    expect(screen.getByRole("dialog", { name: "Take a questionnaire" })).toBeTruthy();
    await act(async () => { resolve(catalog); });
    if (!defaultKey) fireEvent.click(await within(dialog).findByRole("button", { name: /Fixture questionnaire/ }));
    expect(await within(dialog).findByRole("radiogroup", { name: /Example question/ })).toBeTruthy();
    expect(within(dialog).queryByText(message)).toBeNull();
    fireEvent.click(within(dialog).getByRole("radio", { name: "Yes" }));
    expect(within(dialog).getByRole("radio", { name: "Yes" }).getAttribute("aria-checked")).toBe("true");
  });

  it("keeps a mounted questionnaire's answers when a cached catalogue refresh fails", async () => {
    let resolve!: (value: typeof catalog) => void;
    const retry = new Promise<typeof catalog>((done) => { resolve = done; });
    const read = vi.spyOn(api, "getQuestionnaireCatalog").mockRejectedValue(new Error("Catalogue unavailable"));
    const qc = mount("fixture", true);
    const dialog = await screen.findByRole("dialog");
    fireEvent.click(within(dialog).getByRole("radio", { name: "Yes" }));
    await act(async () => { await qc.refetchQueries({ queryKey: ["questionnaire-catalog", "fam_fixture"] }); });
    expect(qc.getQueryState(["questionnaire-catalog", "fam_fixture"])?.status).toBe("error");
    expect((await within(dialog).findByRole("alert")).textContent).toBe(message);
    expect(within(screen.getByRole("dialog")).getByRole("radio", { name: "Yes" }).getAttribute("aria-checked")).toBe("true");
    read.mockReturnValueOnce(retry);
    fireEvent.click(within(dialog).getByRole("button", { name: "Try again", description: message }));
    await waitFor(() => expect(within(dialog).getByRole("button", { name: "Checking…", description: message }).hasAttribute("disabled")).toBe(true));
    expect(within(dialog).getByRole("radio", { name: "Yes" }).getAttribute("aria-checked")).toBe("true");
    await act(async () => { resolve(catalog); });
    await waitFor(() => expect(within(dialog).queryByText(message)).toBeNull());
    expect(within(dialog).getByRole("radio", { name: "Yes" }).getAttribute("aria-checked")).toBe("true");
  });
});

// TWIN: Android TrackParityFollowupTest / iOS AssessmentLauncherTests.
describe("where a warning shows", () => {
  const count = { id: "q2", text: "Synthetic count", input: "count", count_min: 0, count_max: 5, options: [] };
  const flag = { question_id: "q1", min_value: 1, severity: "severe", label: "Synthetic warning", advice: "Synthetic advice", crisis: true };
  const open = async (def: object) => {
    const qc = createQueryClient();
    qc.setQueryData(["questionnaire-catalog", "fam_fixture"], { ...catalog, questionnaires: [{ ...definition, ...def }] });
    render(<QueryClientProvider client={qc}><TakeAssessmentDialog familyId="fam_fixture" memberId="mem_fixture" memberName="Robin" defaultKey="fixture" open /></QueryClientProvider>);
    return within(await screen.findByRole("dialog"));
  };
  const follows = (a: Element, b: Element) =>
    (a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING) !== 0;
  const help = { name: "Where to get help" };

  it("puts it, with where to get help, right after its question and before the next one", async () => {
    const dialog = await open({ questions: [...definition.questions, count], item_flags: [flag] });
    const yes = dialog.getByRole("radio", { name: "Yes" });
    // The live region is there before the warning, or a screen reader stays silent.
    const live = yes.closest("fieldset")!.nextElementSibling!;
    expect(live.getAttribute("aria-live")).toBe("polite");
    fireEvent.click(yes);
    const warning = dialog.getByText("Synthetic warning");
    expect(live.contains(warning)).toBe(true);
    expect(live.contains(dialog.getByRole("region", help))).toBe(true);
    expect(follows(warning, dialog.getByText("2. Synthetic count"))).toBe(true);
    fireEvent.click(dialog.getByRole("radio", { name: "No" }));
    expect(dialog.queryByText("Synthetic warning")).toBeNull();
  });

  it("shows one for a count question too", async () => {
    const dialog = await open({
      questions: [count, ...definition.questions],
      item_flags: [{ ...flag, question_id: "q2", min_value: 3 }],
    });
    fireEvent.change(dialog.getByRole("spinbutton"), { target: { value: "3" } });
    const warning = dialog.getByText("Synthetic warning");
    expect(follows(dialog.getByRole("spinbutton"), warning)).toBe(true);
    expect(follows(warning, dialog.getByRole("radio", { name: "Yes" }))).toBe(true);
  });

  const severe = { category: "mental_health", bands: [{ min: 0, max: 0, label: "Low", severity: "none" }, { min: 1, max: 9, label: "High", severity: "severe" }] };
  it("shows where to get help once for a severe total, beside the crisis answer when there is one", async () => {
    const dialog = await open({ ...severe, item_flags: [flag] });
    fireEvent.click(dialog.getByRole("radio", { name: "Yes" }));
    expect(dialog.getAllByRole("region", help)).toHaveLength(1);
  });

  it("shows no crisis lines for a severe total on a questionnaire they don't fit", async () => {
    const bands = [severe.bands[0], { ...severe.bands[1], advice: "Synthetic doctor advice" }];
    const dialog = await open({ ...severe, category: "respiratory", bands });
    fireEvent.click(dialog.getByRole("radio", { name: "Yes" }));
    expect(dialog.getByText("Synthetic doctor advice").closest('[aria-live="polite"]')).toBeTruthy();
    expect(dialog.queryByRole("region", help)).toBeNull();
  });

  it("still shows where to get help for a severe total with no crisis answer", async () => {
    const dialog = await open({ ...severe, item_flags: [{ ...flag, crisis: false }] });
    fireEvent.click(dialog.getByRole("radio", { name: "Yes" }));
    expect(follows(dialog.getByText("Synthetic warning"), dialog.getByRole("region", help))).toBe(true);
    expect(dialog.getAllByRole("region", help)).toHaveLength(1);
  });
});
