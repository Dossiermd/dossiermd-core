import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { toast } from "sonner";
import { api, ApiError } from "@/lib/api";
import { completeHistoryOf, historyPageOf } from "@/lib/historyPage";
import {
  INTAKE_ALREADY_REVIEWED_MESSAGE,
  INTAKE_ANSWERS_UNPROCESSABLE_MESSAGE,
  INTAKE_DETAIL_UNAVAILABLE_MESSAGE,
} from "@/lib/intakeMessages";
import type { Member } from "@/lib/types";
import type { Schemas } from "@/lib/schema";
import { IntakeCard } from "./IntakeCard";

const role = vi.hoisted(() => ({ canManage: true, canEdit: true }));
vi.mock("@/lib/roles", () => ({ useUnitRole: () => role }));
vi.mock("@/providers/AuthProvider", () => ({ useAuth: () => ({ user: null }) }));
vi.mock("@/components/IntakeDialog", () => ({ IntakeDialog: () => null }));
vi.mock("@/components/IntakeLinkDialog", () => ({ IntakeLinkDialog: () => null }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.clearAllMocks(); role.canManage = true; role.canEdit = true; });
const member = { id: "person_1", display_name: "Alex" } as Member;
const otherMember = { id: "person_2", display_name: "Sam" } as Member;
const summary = (id: string, memberId = member.id): Schemas["IntakeSubmissionSummaryOut"] => ({
  id, member_id: memberId, source: "link", status: "pending", created_at: "2026-10-01T12:00:00Z", applied_at: null,
});
const pending = summary("intake_1");
const detail: Schemas["IntakeSubmissionOut"] = {
  ...pending, answers: { conditions: [{ code: "asthma", label: "Sentinel condition", code_system: 7 }] }, summary: { conditions: 1 },
};
const scopeKey = (familyId = "family_1", memberId = member.id) => ["intake-submissions", familyId, memberId, "pending"];

function mount(opts: { seed?: boolean; familyId?: string; who?: Member } = {}) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  if (opts.seed !== false) client.setQueryData(scopeKey(), completeHistoryOf([pending]));
  const view = (familyId = opts.familyId ?? "family_1", who = opts.who ?? member) =>
    <QueryClientProvider client={client}><IntakeCard familyId={familyId} member={who} /></QueryClientProvider>;
  return { ...render(view()), view, client };
}
const detailQueries = (client: QueryClient, familyId = "family_1") =>
  client.getQueryCache().findAll({ queryKey: ["intake-submission", familyId] });
const approve = () => screen.getByRole("button", { name: "Approve" }) as HTMLButtonElement;
const openDetails = async () => { await userEvent.click(await screen.findByRole("button", { name: "View submitted details" })); };

it("hides cached review data immediately when the current role becomes viewer", async () => {
  const list = vi.spyOn(api, "listIntakeSubmissions").mockResolvedValue(historyPageOf([pending]));
  vi.spyOn(api, "getIntakeSubmission").mockResolvedValue(detail);
  const { rerender, view, client } = mount();
  await openDetails();
  expect(await screen.findByText("Condition: Sentinel condition")).toBeTruthy();
  role.canManage = false; role.canEdit = false;
  list.mockClear();
  rerender(view());
  expect(screen.queryByText(/Pending review/)).toBeNull();
  expect(screen.queryByRole("button", { name: "View submitted details" })).toBeNull();
  expect(list).not.toHaveBeenCalled();
  await waitFor(() => expect(detailQueries(client)).toHaveLength(0));
});

it("removes cached intake review when a stale read gets an ordinary 404", async () => {
  vi.spyOn(api, "listIntakeSubmissions").mockRejectedValue(new ApiError(404, "not found"));
  const { client } = mount();
  await waitFor(() => expect(client.getQueryState(scopeKey())?.status).toBe("error"));
  await waitFor(() => expect(screen.queryByRole("button", { name: "Approve" })).toBeNull());
  expect(screen.queryByText(/Pending review/)).toBeNull();
  expect(toast.success).not.toHaveBeenCalled();
});

it("lists metadata only and fetches the answers once, only when the details are opened", async () => {
  vi.spyOn(api, "listIntakeSubmissions").mockResolvedValue(historyPageOf([pending]));
  const get = vi.spyOn(api, "getIntakeSubmission").mockResolvedValue(detail);
  mount();
  expect(await screen.findByText("Pending review · 1")).toBeTruthy();
  expect(screen.queryByText("No answers were provided.")).toBeNull();
  expect(get).not.toHaveBeenCalled();
  expect(approve().disabled).toBe(true);
  await openDetails();
  expect(await screen.findByText("Condition: Sentinel condition")).toBeTruthy();
  expect(screen.getByText("Conditions: 1")).toBeTruthy();
  expect(get).toHaveBeenCalledOnce();
  expect(get.mock.calls[0].slice(0, 2)).toEqual(["family_1", "intake_1"]);
  expect(approve().disabled).toBe(false);
});

it("says no answers only for a loaded detail that truly has none", async () => {
  vi.spyOn(api, "listIntakeSubmissions").mockResolvedValue(historyPageOf([pending]));
  vi.spyOn(api, "getIntakeSubmission").mockResolvedValue({ ...pending, answers: {}, summary: {} });
  mount();
  await openDetails();
  expect(await screen.findByText("No answers were provided.")).toBeTruthy();
});

it("walks pages 1/2/3 with the server person filter and finds the row only on page 2", async () => {
  const list = vi.spyOn(api, "listIntakeSubmissions").mockImplementation(async (_f, _p, page) =>
    page?.cursor === "c2" ? historyPageOf([pending], "c3") : page?.cursor === "c3" ? historyPageOf([], null) : historyPageOf([], "c2"));
  mount({ seed: false });
  expect(await screen.findByText("Pending review · 1")).toBeTruthy();
  expect(list).toHaveBeenCalledTimes(3);
  for (const call of list.mock.calls) {
    expect(call[0]).toBe("family_1");
    expect(call[1]).toEqual({ status: "pending", member_id: member.id });
  }
  expect(list.mock.calls.map((c) => c[2]?.cursor ?? null)).toEqual([null, "c2", "c3"]);
  expect(screen.queryByRole("button", { name: "Load more" })).toBeNull();
});

it("keeps earlier rows when a later page fails and loads the rest on Load more", async () => {
  let failed = false;
  const list = vi.spyOn(api, "listIntakeSubmissions").mockImplementation(async (_f, _p, page) => {
    if (page?.cursor === "c2") {
      if (!failed) { failed = true; throw new ApiError(500, "down", undefined, true); }
      return historyPageOf([summary("intake_2")], null);
    }
    return historyPageOf([pending], "c2");
  });
  mount({ seed: false });
  expect(await screen.findByText("Loaded 1 questionnaire")).toBeTruthy();
  expect(screen.getAllByRole("button", { name: "Approve" })).toHaveLength(1);
  await userEvent.click(screen.getByRole("button", { name: "Load more" }));
  expect(await screen.findByText("Pending review · 2")).toBeTruthy();
  expect(screen.getAllByRole("button", { name: "Approve" })).toHaveLength(2);
  expect(screen.queryByText(/Loaded/)).toBeNull();
  expect(list.mock.calls[list.mock.calls.length - 1][2]?.cursor).toBe("c2");
});

it("keeps Approve disabled and says so when the detail fails; Reject stays available", async () => {
  vi.spyOn(api, "listIntakeSubmissions").mockResolvedValue(historyPageOf([pending]));
  vi.spyOn(api, "getIntakeSubmission").mockRejectedValue(new ApiError(404, "submission not found", "submission not found", true));
  mount();
  await openDetails();
  expect(await screen.findByText(INTAKE_DETAIL_UNAVAILABLE_MESSAGE)).toBeTruthy();
  expect(screen.queryByText("No answers were provided.")).toBeNull();
  expect(approve().disabled).toBe(true);
  expect((screen.getByRole("button", { name: "Reject" }) as HTMLButtonElement).disabled).toBe(false);
});

it("sends one approve for a double tap and refreshes the list and detail only after success", async () => {
  vi.spyOn(api, "listIntakeSubmissions").mockResolvedValue(historyPageOf([pending]));
  vi.spyOn(api, "getIntakeSubmission").mockResolvedValue(detail);
  let finish: (v: Schemas["IntakeSubmissionOut"]) => void = () => {};
  const apply = vi.spyOn(api, "applyIntakeSubmission").mockReturnValue(new Promise((r) => { finish = r; }));
  const { client } = mount();
  await openDetails();
  await screen.findByText("Condition: Sentinel condition");
  const invalidate = vi.spyOn(client, "invalidateQueries");
  act(() => { fireEvent.click(approve()); fireEvent.click(approve()); });
  await waitFor(() => expect(apply).toHaveBeenCalled());
  fireEvent.click(approve());
  await act(async () => { await Promise.resolve(); });
  expect(apply).toHaveBeenCalledOnce();
  expect(toast.success).not.toHaveBeenCalled();
  expect(invalidate).not.toHaveBeenCalledWith({ queryKey: ["intake-submissions", "family_1"] });
  await act(async () => { finish({ ...detail, status: "applied" }); });
  await waitFor(() => expect(toast.success).toHaveBeenCalledOnce());
  expect(invalidate).toHaveBeenCalledWith({ queryKey: ["intake-submissions", "family_1"] });
  // An intake can hold a birth date, which decides the ranges the measurements card suggests.
  expect(invalidate).toHaveBeenCalledWith({ queryKey: ["measurements", "family_1"] });
});

it.each([
  [new ApiError(422, "x", { code: "intake_answers_unprocessable", message: "server text" }, true), INTAKE_ANSWERS_UNPROCESSABLE_MESSAGE],
  [new ApiError(409, "submission already processed", "submission already processed", true), INTAKE_ALREADY_REVIEWED_MESSAGE],
])("keeps the item on a refused approve and shows the fixed sentence", async (err, message) => {
  vi.spyOn(api, "listIntakeSubmissions").mockResolvedValue(historyPageOf([pending]));
  vi.spyOn(api, "getIntakeSubmission").mockResolvedValue(detail);
  vi.spyOn(api, "applyIntakeSubmission").mockRejectedValue(err);
  mount();
  await openDetails();
  await screen.findByText("Condition: Sentinel condition");
  await userEvent.click(approve());
  await waitFor(() => expect(toast.error).toHaveBeenCalledExactlyOnceWith(message));
  expect(toast.success).not.toHaveBeenCalled();
  expect(screen.getByText("Condition: Sentinel condition")).toBeTruthy();
});

it("offers an explicit refresh after an already-reviewed refusal", async () => {
  const list = vi.spyOn(api, "listIntakeSubmissions").mockResolvedValue(historyPageOf([pending]));
  vi.spyOn(api, "getIntakeSubmission").mockResolvedValue(detail);
  vi.spyOn(api, "rejectIntakeSubmission").mockRejectedValue(new ApiError(409, "submission already processed", "submission already processed", true));
  mount();
  await userEvent.click(await screen.findByRole("button", { name: "Reject" }));
  const refresh = await screen.findByRole("button", { name: "Refresh the list" });
  list.mockClear();
  list.mockResolvedValue(historyPageOf([]));
  await userEvent.click(refresh);
  await waitFor(() => expect(list).toHaveBeenCalledOnce());
});

it("clears a loaded detail when the family changes", async () => {
  vi.spyOn(api, "listIntakeSubmissions").mockImplementation(async (familyId) =>
    familyId === "family_2" ? historyPageOf([summary("intake_9", otherMember.id)]) : historyPageOf([pending]));
  vi.spyOn(api, "getIntakeSubmission").mockResolvedValue(detail);
  const { rerender, view, client } = mount();
  await openDetails();
  expect(await screen.findByText("Condition: Sentinel condition")).toBeTruthy();
  rerender(view("family_2", otherMember));
  await waitFor(() => expect(screen.queryByText("Condition: Sentinel condition")).toBeNull());
  expect(detailQueries(client, "family_1")).toHaveLength(0);
  expect(await screen.findByText("Pending review · 1")).toBeTruthy();
});

it.each(["Approve", "Reject"])("handles a stale %s action's 404 without exposing raw detail", async (action) => {
  vi.spyOn(api, "listIntakeSubmissions").mockResolvedValue(historyPageOf([pending]));
  vi.spyOn(api, "getIntakeSubmission").mockResolvedValue(detail);
  vi.spyOn(api, "applyIntakeSubmission").mockRejectedValue(new ApiError(404, "intake_unavailable"));
  vi.spyOn(api, "rejectIntakeSubmission").mockRejectedValue(new ApiError(404, "intake_unavailable"));
  mount();
  await openDetails();
  await screen.findByText("Condition: Sentinel condition");
  await userEvent.click(screen.getByRole("button", { name: action }));
  await waitFor(() => expect(toast.error).toHaveBeenCalledExactlyOnceWith("This submission is no longer available."));
  expect(toast.success).not.toHaveBeenCalled();
});
