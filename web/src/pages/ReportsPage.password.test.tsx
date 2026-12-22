import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { createMemoryRouter, Link, MemoryRouter, Outlet, RouterProvider } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ReportsPage } from "./ReportsPage";
import { ReportPrintPage } from "./ReportPrintPage";
import { SettingsDraftGuard, useSettingsDraftGuard } from "@/components/settings/SettingsDraftGuard";
import { api, ApiError, LOCAL_PHI_CLEARED_EVENT, NetworkError } from "@/lib/api";
import { adoptRetainedWriteScope } from "@/lib/useFormWrite";
import { SCHEDULE_CREATE_FAILED, SCHEDULE_CREATE_RELOAD_NOTE, SCHEDULE_CREATE_RETRY_NOTE, SCHEDULE_PASSWORD_LEAVE, SCHEDULE_PASSWORD_REPLACE_FAILED, SCHEDULE_PASSWORD_RETRY_NOTE } from "@/lib/sharePasswords";
import { sectionReadError } from "@/lib/readState";
import { UNCONFIRMED_WRITE_MESSAGE } from "@/lib/writeOutcome";
// Within one opening the create's unknown outcome is the canonical presenter's
// copy; a reopened dialog still shows the session-held attempt's UNCONFIRMED_WRITE_MESSAGE.
const KEYED_WRITE_UNKNOWN = "We couldn't confirm whether this was saved. Your details are still here.";
import userEvent from "@testing-library/user-event";
import axe from "axe-core";
import { historyPageOf } from "@/lib/historyPage";
import { REPORT_RECIPIENT_ERROR } from "@/lib/reportRecipients";
import { setUserTimeZone } from "@/lib/utils";

const unit = vi.hoisted(() => ({ id: "family" }));
const auth = vi.hoisted(() => ({ id: "user" }));
vi.mock("@/providers/UnitProvider", () => ({ useUnit: () => ({ activeUnit: { id: unit.id } }) }));
vi.mock("@/providers/AuthProvider", () => ({ useAuth: () => ({ user: { id: auth.id } }) }));
vi.mock("@/components/MemberChip", () => ({ MemberChip: () => null }));
// The builder offers/sends only flag-available sections; null = the real hook (no
// provider here, so nothing is filtered).
const availability = vi.hoisted(() => ({ value: null as string[] | null }));
vi.mock("@/lib/useReportSections", async (original) => {
  const real = await original<typeof import("@/lib/useReportSections")>();
  return { useAvailableReportSections: () => availability.value ?? real.useAvailableReportSections() };
});
vi.mock("@/components/ReportView", () => ({ ReportView: () => null }));
vi.mock("@/components/WriteGate", () => ({ WriteGate: ({ children }: { children: React.ReactNode }) => children }));
// The isolated field carries the real field's error/ref contract; `fieldMode.real`
// mounts the actual RecipientEmailField + Combobox instead.
const fieldMode = vi.hoisted(() => ({ real: false }));
vi.mock("@/components/RecipientEmailField", async (original) => {
  const actual = await original<typeof import("@/components/RecipientEmailField")>();
  return {
    RecipientEmailField: (props: { id: string; value: string; onChange: (v: string) => void; error?: string | null; inputRef?: React.Ref<HTMLInputElement>; familyId: string }) =>
      fieldMode.real ? <actual.RecipientEmailField {...props} /> : <>
        <input id={props.id} ref={props.inputRef} value={props.value} aria-invalid={props.error ? true : undefined}
          aria-describedby={props.error ? `${props.id}-error` : undefined} onChange={(e) => props.onChange(e.target.value)} />
        {props.error && <p id={`${props.id}-error`}>{props.error}</p>}
      </>,
  };
});
// A pre-upgrade client sent its body without today's preflight: `preflight.bypass` stands in for it.
const preflight = vi.hoisted(() => ({ bypass: false }));
vi.mock("@/lib/reportRecipients", async (original) => {
  const actual = await original<typeof import("@/lib/reportRecipients")>();
  return { ...actual, reportRecipientError: (value: string, required: boolean) => preflight.bypass ? null : actual.reportRecipientError(value, required) };
});
// ADR-0061: a device-sealed family (off by default here).
const sealing = vi.hoisted(() => ({ on: false, reseal: null as null | ((family: string, id: string) => Promise<string>) }));
vi.mock("@/lib/useOutwardRefresh", async (original) => {
  const real = await original<typeof import("@/lib/useOutwardRefresh")>();
  return { ...real, useSealsOutward: () => sealing.on };
});
vi.mock("@/lib/outwardFlows", async (original) => {
  const real = await original<typeof import("@/lib/outwardFlows")>();
  return { ...real, resealSchedule: (family: string, id: string) => sealing.reseal!(family, id) };
});
const template = { id: "template", member_id: "person", name: "Weekly summary", sections: ["profile"], created_at: "2026-10-01T12:00:00Z", selection_policy_version: "doctor-v1" };
const schedule = { id: "schedule", template_id: "template", template_name: "Weekly summary", member_id: "person", recipient_email: "recipient@example.com", cadence: "weekly", active: true, password_set: false, next_run_at: "2026-10-17T12:00:00Z", last_status: "Set a password to resume sending this schedule.", created_at: "2026-10-01T12:00:00Z" };
function stubReads(rows: unknown[], savedTemplates: unknown[]) {
  vi.spyOn(api, "listMembers").mockResolvedValue([{ id: "person", user_id: "user", display_name: "Example person" }] as never);
  vi.spyOn(api, "listReportTemplates").mockResolvedValue(savedTemplates as never);
  vi.spyOn(api, "listReportSchedules").mockResolvedValue(rows as never);
  vi.spyOn(api, "getMemberReport").mockResolvedValue({} as never);
}
function mount(rows = [schedule], failedList?: string, savedTemplates = [template]) {
  stubReads(rows, savedTemplates);
  if (failedList === "templates") vi.mocked(api.listReportTemplates).mockRejectedValueOnce(new Error("read failed"));
  if (failedList === "schedules") vi.mocked(api.listReportSchedules).mockRejectedValueOnce(new Error("read failed"));
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const app = () => <QueryClientProvider client={client}><MemoryRouter><ReportsPage /></MemoryRouter></QueryClientProvider>;
  const view = render(app());
  return () => view.rerender(app());
}
const guardedAction = vi.fn();
function GuardedAction() {
  const guard = useSettingsDraftGuard()!;
  return <button type="button" onClick={() => guard.requestLeave(guardedAction)}>Guarded action</button>;
}
/** The page inside the app's one navigation guard, with somewhere else to go. */
function mountRouted(rows = [schedule]) {
  stubReads(rows, [template]);
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const router = createMemoryRouter([{
    element: <SettingsDraftGuard><Link to="/elsewhere">Elsewhere</Link><GuardedAction /><Outlet /></SettingsDraftGuard>,
    children: [{ path: "/reports", element: <ReportsPage /> }, { path: "/elsewhere", element: <p>Another page</p> }],
  }], { initialEntries: ["/reports"] });
  render(<QueryClientProvider client={client}><RouterProvider router={router} /></QueryClientProvider>);
  return {
    leave: async (confirm = false) => {
      await act(() => router.navigate("/elsewhere"));
      if (confirm) fireEvent.click(await screen.findByRole("button", { name: SCHEDULE_PASSWORD_LEAVE.confirmLabel }));
      await screen.findByText("Another page");
    },
    go: (to: string) => act(() => router.navigate(to)),
    back: () => act(() => router.navigate("/reports")),
  };
}
async function submitSchedule(recipient = "recipient@example.com") {
  fireEvent.click(await screen.findByRole("button", { name: "Schedule Weekly summary by email" }));
  fireEvent.change(screen.getByLabelText("Send to"), { target: { value: recipient } });
  fireEvent.click(screen.getByRole("button", { name: "Schedule" }));
}
afterEach(() => { cleanup(); window.dispatchEvent(new Event(LOCAL_PHI_CLEARED_EVENT)); sealing.on = false; sealing.reseal = null; unit.id = "family"; auth.id = "user"; availability.value = null; fieldMode.real = false; preflight.bypass = false; setUserTimeZone(undefined); vi.restoreAllMocks(); });

it("never previews, prints or saves treatments on a default install", async () => {
  // Every shipped flag on except treatments: the builder must not send a section the server 404s.
  availability.value = ["profile", "records", "measurements", "labs", "hereditary", "supplements", "lifestyle",
    "nutrition", "exercise", "sleep", "assessments", "documents", "cycle", "triggers"];
  mount([], undefined, [{ ...template, sections: ["treatments", "records"] }]);
  await waitFor(() => expect(api.getMemberReport).toHaveBeenCalledWith("family", "person", expect.objectContaining({
    sections: ["profile", "records", "measurements", "labs", "supplements", "lifestyle", "exercise", "sleep", "documents"],
  })));
  expect(screen.queryByRole("checkbox", { name: "Treatment cycles" })).toBeNull();
});

// A schedule paused by someone else's widening edit can be resumed by its creator only;
// everyone else sees the server's sentence (the review's own case answers the same way).
it("offers Resume on a schedule paused for section review and shows the server's refusal", async () => {
  const message = "The saved report's sections changed. Only the person who set up this schedule can resume it.";
  const toggle = vi.spyOn(api, "updateReportSchedule").mockRejectedValue(new ApiError(409, message, { code: "report_review_required", message }, true));
  mount([{ ...schedule, active: false, password_set: true,
    last_status: "Review this report’s sections before scheduled sending resumes." }]);
  const resume = await screen.findByRole("switch", { name: "Resume schedule for Weekly summary" });
  expect((resume as HTMLButtonElement).disabled).toBe(false);
  fireEvent.click(resume);
  await waitFor(() => expect(toggle).toHaveBeenCalledWith("family", schedule.id, { active: true }));
  await waitFor(() => expect(screen.getByRole("alert").textContent).toBe(message));
});

it("refetches the report preview with a changed account zone", async () => {
  setUserTimeZone("Asia/Kathmandu");
  const rerender = mount();
  await waitFor(() => expect(api.getMemberReport).toHaveBeenCalledWith("family", "person",
    expect.objectContaining({tz: "Asia/Kathmandu"})));
  setUserTimeZone("Europe/London");
  rerender();
  await waitFor(() => expect(api.getMemberReport).toHaveBeenLastCalledWith("family", "person",
    expect.objectContaining({tz: "Europe/London"})));
});

it("refetches the print report with a changed account zone", async () => {
  setUserTimeZone("Asia/Kathmandu");
  vi.spyOn(api, "getMemberReport").mockResolvedValue({} as never);
  vi.spyOn(window, "print").mockImplementation(() => {});
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const app = () => <QueryClientProvider client={client}>
    <MemoryRouter initialEntries={["/reports/print?member=person"]}><ReportPrintPage /></MemoryRouter>
  </QueryClientProvider>;
  const view = render(app());
  await waitFor(() => expect(api.getMemberReport).toHaveBeenCalledWith("family", "person",
    expect.objectContaining({tz: "Asia/Kathmandu"})));
  setUserTimeZone("Europe/London");
  view.rerender(app());
  await waitFor(() => expect(api.getMemberReport).toHaveBeenLastCalledWith("family", "person",
    expect.objectContaining({tz: "Europe/London"})));
});

it("explains a policy-paused schedule and retains explicit resume and cleanup", async () => {
  const toggle = vi.spyOn(api, "updateReportSchedule").mockRejectedValue(new ApiError(404, "feature not available", undefined, true));
  mount([{ ...schedule, active: false, password_set: true, last_status: "policy_denied" }]);
  expect(await screen.findByText("This action is no longer available for this family.")).toBeTruthy();
  expect(screen.getByRole("button", { name: "Delete schedule for Weekly summary" })).toBeTruthy();
  expect(toggle).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("switch", { name: "Resume schedule for Weekly summary" }));
  await waitFor(() => expect(toggle).toHaveBeenCalledTimes(1));
  await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("This action is no longer available for this family."));
});

it("shows policy refusal when explicitly replacing a schedule password", async () => {
  vi.spyOn(api, "replaceReportSchedulePassword").mockRejectedValue(new ApiError(404, "feature not available", undefined, true));
  mount();
  fireEvent.click(await screen.findByRole("button", { name: "New password for Weekly summary" }));
  fireEvent.click(await screen.findByRole("button", { name: "Replace password" }));
  expect(await screen.findByText("This action is no longer available for this family.")).toBeTruthy();
  expect(api.replaceReportSchedulePassword).toHaveBeenCalledTimes(1);
});

it("shows policy refusal on schedule creation without losing the typed recipient", async () => {
  vi.spyOn(api, "createReportSchedule").mockRejectedValue(new ApiError(404, "feature not available", undefined, true));
  mount();
  fireEvent.click(await screen.findByRole("button", { name: "Schedule Weekly summary by email" }));
  fireEvent.change(screen.getByLabelText("Send to"), { target: { value: "recipient@example.com" } });
  fireEvent.click(screen.getByRole("button", { name: "Schedule" }));
  expect(await screen.findByText("This action is no longer available for this family.")).toBeTruthy();
  expect((screen.getByLabelText("Send to") as HTMLInputElement).value).toBe("recipient@example.com");
  expect(api.createReportSchedule).toHaveBeenCalledTimes(1);
});

it("shows and copies the schedule password once after creation, then clears it on close", async () => {
  const create = vi.spyOn(api, "createReportSchedule").mockResolvedValue({ ...schedule, password: "created-password" } as never);
  const clipboard = vi.fn().mockResolvedValue(undefined);
  Object.defineProperty(navigator, "clipboard", { value: { writeText: clipboard }, configurable: true });
  mount();
  fireEvent.click(await screen.findByRole("button", { name: "Schedule Weekly summary by email" }));
  fireEvent.change(screen.getByLabelText("Send to"), { target: { value: "recipient@example.com" } });
  fireEvent.click(screen.getByRole("button", { name: "Schedule" }));
  expect(await screen.findByText("created-password")).toBeTruthy();
  expect(create).toHaveBeenCalledWith("family", expect.objectContaining({ shows_password: true }), {
    idempotencyKey: expect.stringMatching(/^[a-f0-9]{32}$/),
  });
  expect(screen.getByText(/Emails do not include it; give it to the recipient another way/)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Copy Password" }));
  await waitFor(() => expect(clipboard).toHaveBeenCalledWith("created-password"));
  fireEvent.click(screen.getByRole("button", { name: "Done" }));
  expect(screen.queryByText("created-password")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Schedule Weekly summary by email" }));
  expect(screen.queryByText("created-password")).toBeNull();
});

it("guards leaving while a shown-once schedule password is waiting", async () => {
  vi.spyOn(api, "replaceReportSchedulePassword").mockResolvedValue({ password: "keep-password" });
  mountRouted();
  fireEvent.click(await screen.findByRole("button", { name: "New password for Weekly summary" }));
  fireEvent.click(screen.getByRole("button", { name: "Replace password" }));
  await screen.findByText("keep-password");
  const leaving = new Event("beforeunload", { cancelable: true });
  expect(window.dispatchEvent(leaving)).toBe(false);
  fireEvent.click(screen.getByRole("button", { name: "Done" }));
  expect(window.dispatchEvent(new Event("beforeunload", { cancelable: true }))).toBe(true);
});

it("asks before in-app navigation drops a shown-once password", async () => {
  vi.spyOn(api, "replaceReportSchedulePassword").mockResolvedValue({ password: "keep-password" });
  mountRouted();
  fireEvent.click(await screen.findByRole("button", { name: "New password for Weekly summary" }));
  fireEvent.click(screen.getByRole("button", { name: "Replace password" }));
  await screen.findByText("keep-password");
  fireEvent.click(screen.getByText("Elsewhere"));
  expect(await screen.findByRole("dialog", { name: SCHEDULE_PASSWORD_LEAVE.title })).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: SCHEDULE_PASSWORD_LEAVE.cancelLabel }));
  await waitFor(() => expect(screen.queryByText(SCHEDULE_PASSWORD_LEAVE.title)).toBeNull());
  expect(screen.getByText("keep-password")).toBeTruthy();
  fireEvent.click(screen.getByText("Elsewhere"));
  fireEvent.click(await screen.findByRole("button", { name: SCHEDULE_PASSWORD_LEAVE.confirmLabel }));
  expect(await screen.findByText("Another page")).toBeTruthy();
  expect(screen.queryByText("keep-password")).toBeNull();
});

it("navigates freely once the password is closed", async () => {
  vi.spyOn(api, "replaceReportSchedulePassword").mockResolvedValue({ password: "keep-password" });
  mountRouted();
  fireEvent.click(await screen.findByRole("button", { name: "New password for Weekly summary" }));
  fireEvent.click(screen.getByRole("button", { name: "Replace password" }));
  await screen.findByText("keep-password");
  fireEvent.click(screen.getByRole("button", { name: "Done" }));
  fireEvent.click(screen.getByText("Elsewhere"));
  expect(await screen.findByText("Another page")).toBeTruthy();
});

it("replays a lost create with the same key and body after leaving the page and coming back", async () => {
  const create = vi.spyOn(api, "createReportSchedule").mockRejectedValueOnce(new NetworkError("response lost"))
    .mockResolvedValue({ ...schedule, password: "recovered-password" } as never);
  const nav = mountRouted();
  await submitSchedule();
  await screen.findByText(SCHEDULE_CREATE_RETRY_NOTE);
  expect(screen.getByText(SCHEDULE_CREATE_RELOAD_NOTE)).toBeTruthy();
  await nav.leave();
  await nav.back();
  fireEvent.click(await screen.findByRole("button", { name: "Schedule Weekly summary by email" }));
  expect(screen.getByText(SCHEDULE_CREATE_RETRY_NOTE)).toBeTruthy();
  expect(screen.getByLabelText("Send to")).toHaveProperty("value", "recipient@example.com");
  fireEvent.click(screen.getByRole("button", { name: "Schedule" }));
  expect(await screen.findByText("recovered-password")).toBeTruthy();
  expect(create.mock.calls[1]).toEqual(create.mock.calls[0]);
});

it.each(["create", "replace"] as const)("asks before leaving while a %s is still on its way, and never shows its late password", async (action) => {
  let resolve!: (result: never) => void;
  const write = vi.spyOn(api, action === "create" ? "createReportSchedule" : "replaceReportSchedulePassword")
    .mockImplementation(() => new Promise<never>((done) => { resolve = done; }));
  const nav = mountRouted();
  if (action === "create") await submitSchedule();
  else {
    fireEvent.click(await screen.findByRole("button", { name: "New password for Weekly summary" }));
    fireEvent.click(screen.getByRole("button", { name: "Replace password" }));
  }
  await waitFor(() => expect(write).toHaveBeenCalledTimes(1));
  await nav.leave(true);
  await act(async () => resolve({ ...schedule, password: "unseen-password" } as never));
  await nav.back();
  expect(await screen.findByText("Email schedules")).toBeTruthy();
  expect(screen.queryByText("unseen-password")).toBeNull();
  // The create is confirmed, so Schedule starts a new one; New password recovers a password.
  fireEvent.click(await screen.findByRole("button", { name: "Schedule Weekly summary by email" }));
  expect(screen.queryByText(SCHEDULE_CREATE_RETRY_NOTE)).toBeNull();
  expect(screen.getByLabelText("Send to")).toHaveProperty("value", "");
});

it("keeps holding a password that arrives after a confirmed navigation within the page", async () => {
  let resolve!: (result: { password: string }) => void;
  vi.spyOn(api, "replaceReportSchedulePassword").mockImplementation(() => new Promise((done) => { resolve = done; }));
  const nav = mountRouted();
  fireEvent.click(await screen.findByRole("button", { name: "New password for Weekly summary" }));
  fireEvent.click(screen.getByRole("button", { name: "Replace password" }));
  await waitFor(() => expect(api.replaceReportSchedulePassword).toHaveBeenCalled());
  await nav.go("/reports?member=person");
  fireEvent.click(await screen.findByRole("button", { name: SCHEDULE_PASSWORD_LEAVE.confirmLabel }));
  await act(async () => resolve({ password: "late-password" }));
  expect(await screen.findByText("late-password")).toBeTruthy();
  expect(window.dispatchEvent(new Event("beforeunload", { cancelable: true }))).toBe(false);
  fireEvent.click(screen.getByText("Elsewhere"));
  expect(await screen.findByRole("dialog", { name: SCHEDULE_PASSWORD_LEAVE.title })).toBeTruthy();
});

it("closes the leave dialog for good when a sign-out and browser Back are both waiting", async () => {
  vi.spyOn(api, "replaceReportSchedulePassword").mockResolvedValue({ password: "keep-password" });
  const nav = mountRouted();
  fireEvent.click(await screen.findByRole("button", { name: "New password for Weekly summary" }));
  fireEvent.click(screen.getByRole("button", { name: "Replace password" }));
  await screen.findByText("keep-password");
  fireEvent.click(screen.getByText("Guarded action"));
  await nav.leave(true);
  await waitFor(() => expect(screen.queryByText(SCHEDULE_PASSWORD_LEAVE.title)).toBeNull());
  expect(guardedAction).not.toHaveBeenCalled();
});

it("lets a reopened lost create be given up after a review, with a fresh key", async () => {
  const create = vi.spyOn(api, "createReportSchedule").mockRejectedValue(new NetworkError("response lost"));
  mount();
  await submitSchedule();
  await screen.findByText(SCHEDULE_CREATE_RETRY_NOTE);
  fireEvent.click(screen.getByRole("button", { name: "Close" }));
  fireEvent.click(await screen.findByRole("button", { name: "Schedule Weekly summary by email" }));
  fireEvent.click(screen.getByRole("button", { name: "Start a new entry" }));
  fireEvent.click(screen.getByRole("button", { name: "Start new entry" }));
  expect(screen.queryByText(SCHEDULE_CREATE_RETRY_NOTE)).toBeNull();
  fireEvent.change(screen.getByLabelText("Send to"), { target: { value: "second@example.com" } });
  fireEvent.click(screen.getByRole("button", { name: "Schedule" }));
  await waitFor(() => expect(create).toHaveBeenCalledTimes(2));
  expect(create.mock.calls[1][1].recipient_email).toBe("second@example.com");
  expect(create.mock.calls[1][2]?.idempotencyKey).not.toBe(create.mock.calls[0][2]?.idempotencyKey);
});

it.each([
  ["a session end", () => window.dispatchEvent(new Event(LOCAL_PHI_CLEARED_EVENT))],
  ["a family switch", () => { adoptRetainedWriteScope("user", "family"); adoptRetainedWriteScope("user", "other-family"); adoptRetainedWriteScope("user", "family"); }],
  ["another login", () => { adoptRetainedWriteScope("user", "family"); adoptRetainedWriteScope("other-user", "family"); }],
])("forgets a lost create after %s", async (_name, boundary) => {
  const create = vi.spyOn(api, "createReportSchedule").mockRejectedValue(new NetworkError("response lost"));
  const nav = mountRouted();
  await submitSchedule();
  await screen.findByText(SCHEDULE_CREATE_RETRY_NOTE);
  await nav.leave();
  boundary();
  await nav.back();
  fireEvent.click(await screen.findByRole("button", { name: "Schedule Weekly summary by email" }));
  expect(screen.queryByText(SCHEDULE_CREATE_RETRY_NOTE)).toBeNull();
  expect(screen.getByLabelText("Send to")).toHaveProperty("value", "");
  fireEvent.click(screen.getByRole("button", { name: "Close" }));
  await submitSchedule();
  await waitFor(() => expect(create).toHaveBeenCalledTimes(2));
  expect(create.mock.calls[1][2]?.idempotencyKey).not.toBe(create.mock.calls[0][2]?.idempotencyKey);
});

it("starts over after an attempt too old to replay", async () => {
  const create = vi.spyOn(api, "createReportSchedule").mockRejectedValue(new NetworkError("response lost"));
  mount();
  await submitSchedule();
  await screen.findByText(SCHEDULE_CREATE_RETRY_NOTE);
  const now = Date.now();
  vi.spyOn(Date, "now").mockReturnValue(now + 7 * 86_400_000);
  fireEvent.click(screen.getByRole("button", { name: "Retry" }));
  fireEvent.click(await screen.findByRole("button", { name: "Start a new entry" }));
  fireEvent.click(screen.getByRole("button", { name: "Start new entry" }));
  expect(screen.queryByText(SCHEDULE_CREATE_RETRY_NOTE)).toBeNull();
  expect(screen.queryByText(SCHEDULE_CREATE_FAILED)).toBeNull();
  fireEvent.change(screen.getByLabelText("Send to"), { target: { value: "recipient@example.com" } });
  fireEvent.click(screen.getByRole("button", { name: "Schedule" }));
  await waitFor(() => expect(create).toHaveBeenCalledTimes(2));
  expect(create.mock.calls[1][2]?.idempotencyKey).not.toBe(create.mock.calls[0][2]?.idempotencyKey);
});

it("keeps an unknown create's key and guidance across closing and reopening", async () => {
  const create = vi.spyOn(api, "createReportSchedule").mockRejectedValueOnce(new Error("response lost"))
    .mockResolvedValue({ ...schedule, password: "recovered-password" } as never);
  mount();
  fireEvent.click(await screen.findByRole("button", { name: "Schedule Weekly summary by email" }));
  fireEvent.change(screen.getByLabelText("Send to"), { target: { value: "recipient@example.com" } });
  fireEvent.click(screen.getByRole("button", { name: "Schedule" }));
  expect(await screen.findByText(SCHEDULE_CREATE_RETRY_NOTE)).toBeTruthy();
  await waitFor(() => expect(api.listReportSchedules).toHaveBeenCalledTimes(2));
  fireEvent.click(screen.getByRole("button", { name: "Close" }));
  await waitFor(() => expect(api.listReportSchedules).toHaveBeenCalledTimes(3));
  fireEvent.click(screen.getByRole("button", { name: "Schedule Weekly summary by email" }));
  expect(screen.getByText(UNCONFIRMED_WRITE_MESSAGE)).toBeTruthy();
  expect(screen.getByText(SCHEDULE_CREATE_RETRY_NOTE)).toBeTruthy();
  expect(screen.getByLabelText("Send to")).toHaveProperty("value", "recipient@example.com");
  fireEvent.click(screen.getByRole("button", { name: "Schedule" }));
  await screen.findByText("recovered-password");
  expect(create.mock.calls[0][2]).toEqual(create.mock.calls[1][2]);
});

it("never reuses a schedule retry key after the active family changes while the modal is open", async () => {
  const create = vi.spyOn(api, "createReportSchedule").mockRejectedValue(new Error("response lost"));
  const rerender = mount();
  fireEvent.click(await screen.findByRole("button", { name: "Schedule Weekly summary by email" }));
  fireEvent.change(screen.getByLabelText("Send to"), { target: { value: "recipient@example.com" } });
  fireEvent.click(screen.getByRole("button", { name: "Schedule" }));
  await screen.findByText(SCHEDULE_CREATE_RETRY_NOTE);
  unit.id = "other-family";
  rerender();
  fireEvent.click(await screen.findByRole("button", { name: "Schedule Weekly summary by email" }));
  fireEvent.change(await screen.findByLabelText("Send to"), { target: { value: "recipient@example.com" } });
  fireEvent.click(screen.getByRole("button", { name: "Schedule" }));
  await screen.findByText(SCHEDULE_CREATE_RETRY_NOTE);
  expect(create.mock.calls[0][0]).toBe("family");
  expect(create.mock.calls[1][0]).toBe("other-family");
  expect(create.mock.calls[0][2]).not.toEqual(create.mock.calls[1][2]);
  unit.id = "family";
  rerender();
  fireEvent.click(await screen.findByRole("button", { name: "Schedule Weekly summary by email" }));
  fireEvent.change(await screen.findByLabelText("Send to"), { target: { value: "recipient@example.com" } });
  fireEvent.click(screen.getByRole("button", { name: "Schedule" }));
  await waitFor(() => expect(create).toHaveBeenCalledTimes(3));
  expect(create.mock.calls[0][2]).not.toEqual(create.mock.calls[2][2]);
});

it.each([false, true])("shows a passwordless schedule as paused (active: %s)", async (active) => {
  mount([{ ...schedule, active, password_set: false, last_status: "" }]);
  expect(await screen.findByText(/Weekly → recipient@example.com · paused/)).toBeTruthy();
  expect(screen.queryByText(/· next /)).toBeNull();
});

it("keeps the shown-once password through Escape, outside clicks and the close icon", async () => {
  const user = userEvent.setup({ pointerEventsCheck: 0 });
  vi.spyOn(api, "replaceReportSchedulePassword").mockResolvedValue({ password: "keep-password" });
  mount();
  await user.click(await screen.findByRole("button", { name: "New password for Weekly summary" }));
  await user.click(screen.getByRole("button", { name: "Replace password" }));
  expect(await screen.findByText("keep-password")).toBeTruthy();
  await user.keyboard("{Escape}");
  expect(screen.getByText("keep-password")).toBeTruthy();
  await user.click(document.body);
  expect(screen.getByText("keep-password")).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Close" })).toBeNull();
  expect(screen.getByText("keep-password")).toBeTruthy();
  await user.click(screen.getByRole("button", { name: "Done" }));
  expect(screen.queryByText("keep-password")).toBeNull();
});

it("disables every New password action while a replacement is pending", async () => {
  let resolve!: (result: { password: string }) => void;
  const replace = vi.spyOn(api, "replaceReportSchedulePassword").mockImplementation(() =>
    new Promise((done) => { resolve = done; }),
  );
  mount([schedule, { ...schedule, id: "second", template_name: "Second summary" }]);
  fireEvent.click(await screen.findByRole("button", { name: "New password for Weekly summary" }));
  fireEvent.click(screen.getByRole("button", { name: "Replace password" }));
  await waitFor(() => {
    expect(screen.getByRole("button", { name: "New password for Weekly summary" })).toHaveProperty("disabled", true);
    expect(screen.getByRole("button", { name: "New password for Second summary" })).toHaveProperty("disabled", true);
    expect(screen.getByRole("button", { name: "Schedule Weekly summary by email" })).toHaveProperty("disabled", true);
  });
  fireEvent.click(screen.getByRole("button", { name: "New password for Second summary" }));
  expect(replace).toHaveBeenCalledTimes(1);
  resolve({ password: "first-password" });
  expect(await screen.findByText("first-password")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Done" }));
  expect(screen.getByRole("button", { name: "New password for Second summary" })).toHaveProperty("disabled", false);
  fireEvent.click(screen.getByRole("button", { name: "New password for Second summary" }));
  fireEvent.click(screen.getByRole("button", { name: "Replace password" }));
  await waitFor(() => expect(replace).toHaveBeenCalledTimes(2));
  expect(replace).toHaveBeenLastCalledWith("family", "second");
  resolve({ password: "second-password" });
  expect(await screen.findByText("second-password")).toBeTruthy();
});

it("recovers an unconfirmed create with the same key and starts a fresh key on reopening", async () => {
  const create = vi.spyOn(api, "createReportSchedule")
    .mockRejectedValueOnce(new Error("response lost"))
    .mockResolvedValue({ ...schedule, password: "recovered-password" } as never);
  mount();
  fireEvent.click(await screen.findByRole("button", { name: "Schedule Weekly summary by email" }));
  fireEvent.change(screen.getByLabelText("Send to"), { target: { value: "recipient@example.com" } });
  fireEvent.click(screen.getByRole("button", { name: "Schedule" }));
  expect(await screen.findByText(KEYED_WRITE_UNKNOWN)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Schedule" }));
  expect(await screen.findByText("recovered-password")).toBeTruthy();
  expect(create.mock.calls[0][2]).toEqual(create.mock.calls[1][2]);
  fireEvent.click(screen.getByRole("button", { name: "Done" }));
  fireEvent.click(screen.getByRole("button", { name: "Schedule Weekly summary by email" }));
  fireEvent.change(screen.getByLabelText("Send to"), { target: { value: "recipient@example.com" } });
  fireEvent.click(screen.getByRole("button", { name: "Schedule" }));
  await screen.findByText("recovered-password");
  expect(create.mock.calls[2][2]).not.toEqual(create.mock.calls[0][2]);
});

it("handles a paused create response without opening an empty password dialog", async () => {
  vi.spyOn(api, "createReportSchedule").mockResolvedValue({ ...schedule, password: null } as never);
  mount();
  fireEvent.click(await screen.findByRole("button", { name: "Schedule Weekly summary by email" }));
  fireEvent.change(screen.getByLabelText("Send to"), { target: { value: "recipient@example.com" } });
  fireEvent.click(screen.getByRole("button", { name: "Schedule" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(screen.getByText(/Set a password to resume sending this schedule/)).toBeTruthy();
});

it("shows the legacy status and the replacement password with copy", async () => {
  const replace = vi.spyOn(api, "replaceReportSchedulePassword").mockResolvedValue({ password: "replacement-password" });
  mount();
  expect(await screen.findByText(/Set a password to resume sending this schedule/)).toBeTruthy();
  fireEvent.click(await screen.findByRole("button", { name: "New password for Weekly summary" }));
  expect(replace).not.toHaveBeenCalled();
  expect(screen.getByText("Links already sent keep their old password. Future links will need the new one, which you'll see once.")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
  expect(replace).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "New password for Weekly summary" }));
  fireEvent.click(screen.getByRole("button", { name: "Replace password" }));
  expect(await screen.findByText("replacement-password")).toBeTruthy();
  expect(replace).toHaveBeenCalledWith("family", "schedule");
  expect(screen.getByRole("button", { name: "Copy Password" })).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Done" }));
  expect(screen.queryByText("replacement-password")).toBeNull();
});

it("keeps a pending create open and recovers with its original key", async () => {
  const user = userEvent.setup({ pointerEventsCheck: 0 });
  let reject!: (error: Error) => void;
  const create = vi.spyOn(api, "createReportSchedule")
    .mockReturnValueOnce(new Promise((_, fail) => { reject = fail; }))
    .mockResolvedValue({ ...schedule, password: "recovered" } as never);
  mount();
  await user.click(await screen.findByRole("button", { name: "Schedule Weekly summary by email" }));
  await user.type(screen.getByLabelText("Send to"), "recipient@example.com");
  await user.click(screen.getByRole("button", { name: "Schedule" }));
  await waitFor(() => expect(screen.getByRole("button", { name: "New password for Weekly summary", hidden: true })).toHaveProperty("disabled", true));
  await user.keyboard("{Escape}");
  await user.click(document.body);
  fireEvent.click(screen.getByRole("button", { name: "Close" }));
  expect(screen.getByLabelText("Send to")).toHaveProperty("value", "recipient@example.com");
  reject(new Error("response lost"));
  expect(await screen.findByText(KEYED_WRITE_UNKNOWN)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Schedule" }));
  expect(await screen.findByText("recovered")).toBeTruthy();
  expect(create.mock.calls[0][2]).toEqual(create.mock.calls[1][2]);
});

it.each([400, 422])("unlocks a refused unknown create replay and corrects it with the same key (%s)", async (status) => {
  const create = vi.spyOn(api, "createReportSchedule")
    .mockRejectedValueOnce(new Error("response lost"))
    .mockRejectedValueOnce(new ApiError(status, "refused", undefined, true))
    .mockResolvedValue({ ...schedule, password: "corrected-password" } as never);
  mount();
  // Sent by a pre-upgrade client (no preflight), so the malformed body is the frozen one.
  preflight.bypass = true;
  fireEvent.click(await screen.findByRole("button", { name: "Schedule Weekly summary by email" }));
  fireEvent.change(screen.getByLabelText("Send to"), { target: { value: " bad address@ " } });
  fireEvent.change(screen.getByLabelText("Cadence"), { target: { value: "weekly" } });
  fireEvent.click(screen.getByRole("button", { name: "Schedule" }));
  await screen.findByText(KEYED_WRITE_UNKNOWN);
  preflight.bypass = false;
  fireEvent.click(screen.getByRole("button", { name: "Close" }));
  fireEvent.click(screen.getByRole("button", { name: "Schedule Weekly summary by email" }));
  fireEvent.click(screen.getByRole("button", { name: "Schedule" }));
  await screen.findByText(SCHEDULE_CREATE_FAILED);
  expect(screen.queryByText(SCHEDULE_CREATE_RETRY_NOTE)).toBeNull();
  expect(screen.getByLabelText("Send to").matches(":disabled")).toBe(false);
  expect(screen.getByLabelText("Cadence").matches(":disabled")).toBe(false);
  expect(screen.getByLabelText("Send to")).toHaveProperty("value", "bad address@");
  expect(screen.getByLabelText("Cadence")).toHaveProperty("value", "weekly");
  fireEvent.click(screen.getByRole("button", { name: "Close" }));
  fireEvent.click(screen.getByRole("button", { name: "Schedule Weekly summary by email" }));
  expect(screen.getByLabelText("Send to")).toHaveProperty("value", "bad address@");
  expect(screen.getByLabelText("Cadence")).toHaveProperty("value", "weekly");
  fireEvent.change(screen.getByLabelText("Send to"), { target: { value: "corrected@example.test" } });
  fireEvent.click(screen.getByRole("button", { name: "Schedule" }));
  await screen.findByText("corrected-password");
  expect(create.mock.calls[1]).toEqual(create.mock.calls[0]);
  expect(create.mock.calls[2][1]).toEqual({
    template_id: "template", recipient_email: "corrected@example.test", cadence: "weekly", shows_password: true,
  });
  expect(create.mock.calls.map((call) => call[2])).toEqual(Array(3).fill(create.mock.calls[0][2]));
});

it("keeps a non-JSON 422 unknown create replay read-only", async () => {
  const create = vi.spyOn(api, "createReportSchedule")
    .mockRejectedValueOnce(new Error("response lost"))
    .mockRejectedValueOnce(new ApiError(422, "portal page"));
  mount();
  fireEvent.click(await screen.findByRole("button", { name: "Schedule Weekly summary by email" }));
  fireEvent.change(screen.getByLabelText("Send to"), { target: { value: "recipient@example.com" } });
  fireEvent.change(screen.getByLabelText("Cadence"), { target: { value: "weekly" } });
  fireEvent.click(screen.getByRole("button", { name: "Schedule" }));
  await screen.findByText(KEYED_WRITE_UNKNOWN);
  fireEvent.click(screen.getByRole("button", { name: "Schedule" }));
  await waitFor(() => expect(create).toHaveBeenCalledTimes(2));
  await waitFor(() => expect(screen.getByRole("button", { name: "Schedule" })).toHaveProperty("disabled", false));
  expect(screen.getByText(SCHEDULE_CREATE_RETRY_NOTE)).toBeTruthy();
  expect(screen.getByLabelText("Send to").matches(":disabled")).toBe(true);
  expect(screen.getByLabelText("Cadence").matches(":disabled")).toBe(true);
  expect(screen.getByLabelText("Send to")).toHaveProperty("value", "recipient@example.com");
  expect(screen.getByLabelText("Cadence")).toHaveProperty("value", "weekly");
  expect(create.mock.calls[1]).toEqual(create.mock.calls[0]);
});

it.each([401, 403, 429])("keeps an unknown create replay read-only after %s", async (status) => {
  const create = vi.spyOn(api, "createReportSchedule")
    .mockRejectedValueOnce(new Error("response lost"))
    .mockRejectedValueOnce(new ApiError(status, "retry later"));
  mount();
  fireEvent.click(await screen.findByRole("button", { name: "Schedule Weekly summary by email" }));
  fireEvent.change(screen.getByLabelText("Send to"), { target: { value: "recipient@example.com" } });
  fireEvent.click(screen.getByRole("button", { name: "Schedule" }));
  await screen.findByText(KEYED_WRITE_UNKNOWN);
  fireEvent.click(screen.getByRole("button", { name: "Schedule" }));
  await waitFor(() => expect(create).toHaveBeenCalledTimes(2));
  await waitFor(() => expect(screen.getByRole("button", { name: "Schedule" })).toHaveProperty("disabled", false));
  expect(screen.getByText(SCHEDULE_CREATE_RETRY_NOTE)).toBeTruthy();
  expect(screen.getByLabelText("Send to").matches(":disabled")).toBe(true);
  expect(screen.getByLabelText("Cadence").matches(":disabled")).toBe(true);
  expect(create.mock.calls[1]).toEqual(create.mock.calls[0]);
});

it.each([422, 404, 409])("shows a refused create and drops only a spent key (%s)", async (status) => {
  const create = vi.spyOn(api, "createReportSchedule")
    .mockRejectedValueOnce(new ApiError(status, "internal detail", undefined, true))
    .mockResolvedValue({ ...schedule, password: "retry-password" } as never);
  mount();
  fireEvent.click(await screen.findByRole("button", { name: "Schedule Weekly summary by email" }));
  fireEvent.change(screen.getByLabelText("Send to"), { target: { value: "recipient@example.com" } });
  fireEvent.click(screen.getByRole("button", { name: "Schedule" }));
  expect(await screen.findByText(SCHEDULE_CREATE_FAILED)).toBeTruthy();
  expect(screen.queryByText(UNCONFIRMED_WRITE_MESSAGE)).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Schedule" }));
  await screen.findByText("retry-password");
  if (status === 422) expect(create.mock.calls[0][2]).toEqual(create.mock.calls[1][2]);
  else expect(create.mock.calls[0][2]).not.toEqual(create.mock.calls[1][2]);
});

it.each([400, 422])("keeps the latest typed schedule draft after a definite refusal (%s)", async (status) => {
  const create = vi.spyOn(api, "createReportSchedule")
    .mockRejectedValueOnce(new ApiError(status, "refused", undefined, true))
    .mockResolvedValue({ ...schedule, password: "corrected-password" } as never);
  mount();
  fireEvent.click(await screen.findByRole("button", { name: "Schedule Weekly summary by email" }));
  fireEvent.change(screen.getByLabelText("Send to"), { target: { value: "first@example.test" } });
  fireEvent.click(screen.getByRole("button", { name: "Schedule" }));
  await screen.findByText(SCHEDULE_CREATE_FAILED);
  fireEvent.change(screen.getByLabelText("Send to"), { target: { value: " edited@example.test " } });
  fireEvent.change(screen.getByLabelText("Cadence"), { target: { value: "weekly" } });
  fireEvent.click(screen.getByRole("button", { name: "Close" }));
  fireEvent.click(screen.getByRole("button", { name: "Schedule Weekly summary by email" }));
  expect(screen.getByLabelText("Send to")).toHaveProperty("value", " edited@example.test ");
  expect(screen.getByLabelText("Cadence")).toHaveProperty("value", "weekly");
  expect(screen.getByLabelText("Send to").matches(":disabled")).toBe(false);
  fireEvent.click(screen.getByRole("button", { name: "Schedule" }));
  await screen.findByText("corrected-password");
  expect(create.mock.calls[1][1]).toEqual({
    template_id: "template", recipient_email: "edited@example.test", cadence: "weekly", shows_password: true,
  });
  expect(create.mock.calls[1][2]).toEqual(create.mock.calls[0][2]);
});

it.each(["family", "template"])("scopes a never-submitted schedule draft across close/reopen and %s switches", async (scope) => {
  const create = vi.spyOn(api, "createReportSchedule");
  const rerender = mount([schedule], undefined, [{ ...template, id: "other-template", name: "Second summary" }, template]);
  fireEvent.click(await screen.findByRole("button", { name: "Schedule Weekly summary by email" }));
  fireEvent.change(screen.getByLabelText("Send to"), { target: { value: " draft@example.com " } });
  fireEvent.change(screen.getByLabelText("Cadence"), { target: { value: "weekly" } });
  fireEvent.click(screen.getByRole("button", { name: "Close" }));
  fireEvent.click(screen.getByRole("button", { name: "Schedule Weekly summary by email" }));
  expect(screen.getByLabelText("Send to")).toHaveProperty("value", " draft@example.com ");
  expect(screen.getByLabelText("Cadence")).toHaveProperty("value", "weekly");
  expect(screen.getByLabelText("Send to").matches(":disabled")).toBe(false);
  fireEvent.click(screen.getByRole("button", { name: "Close" }));
  if (scope === "family") unit.id = "other-family";
  rerender();
  fireEvent.click(await screen.findByRole("button", { name: scope === "family" ? "Schedule Weekly summary by email" : "Schedule Second summary by email" }));
  expect(screen.getByLabelText("Send to")).toHaveProperty("value", "");
  expect(screen.getByLabelText("Cadence")).toHaveProperty("value", "monthly");
  fireEvent.change(screen.getByLabelText("Send to"), { target: { value: "other@example.com" } });
  fireEvent.click(screen.getByRole("button", { name: "Close" }));
  unit.id = "family";
  rerender();
  fireEvent.click(await screen.findByRole("button", { name: "Schedule Weekly summary by email" }));
  expect(screen.getByLabelText("Send to")).toHaveProperty("value", scope === "family" ? "" : " draft@example.com ");
  expect(screen.getByLabelText("Cadence")).toHaveProperty("value", scope === "family" ? "monthly" : "weekly");
  expect(create).not.toHaveBeenCalled();
});

it("names the actual recipient when a replay differs from the retained request", async () => {
  vi.spyOn(api, "createReportSchedule")
    .mockRejectedValueOnce(new Error("response lost"))
    .mockResolvedValue({ ...schedule, password: "replayed-password" } as never);
  mount();
  fireEvent.click(await screen.findByRole("button", { name: "Schedule Weekly summary by email" }));
  fireEvent.change(screen.getByLabelText("Send to"), { target: { value: "different@example.com" } });
  fireEvent.click(screen.getByRole("button", { name: "Schedule" }));
  await screen.findByText(KEYED_WRITE_UNKNOWN);
  fireEvent.click(screen.getByRole("button", { name: "Schedule" }));
  expect(await screen.findByText("Links go to recipient@example.com.")).toBeTruthy();
  expect(screen.getByText("This schedule was already created for recipient@example.com. Delete it and create a new one if that's not right.")).toBeTruthy();
});

it.each([
  ["Dr Smith <Smith@Clinic.example.org>", "smith@clinic.example.org"],
  ["recipient@xn--bcher-kva.example", "recipient@bücher.example"],
  ["recipient@BÜCHER.example", "recipient@bücher.example"],
])("does not warn about a normalised recipient on first create (%s)", async (submitted, returned) => {
  vi.spyOn(api, "createReportSchedule").mockResolvedValue({ ...schedule, recipient_email: returned, password: "created-password" } as never);
  mount();
  fireEvent.click(await screen.findByRole("button", { name: "Schedule Weekly summary by email" }));
  fireEvent.change(screen.getByLabelText("Send to"), { target: { value: submitted } });
  fireEvent.click(screen.getByRole("button", { name: "Schedule" }));
  expect(await screen.findByText(`Links go to ${returned}.`)).toBeTruthy();
  expect(screen.queryByText(/This schedule was already created for/)).toBeNull();
});

it.each([
  ["Dr Smith <Smith@Clinic.example.org>", "smith@clinic.example.org"],
  ["recipient@xn--bcher-kva.example", "recipient@bücher.example"],
])("compares normalised recipients on an unknown-outcome retry (%s)", async (submitted, returned) => {
  const create = vi.spyOn(api, "createReportSchedule")
    .mockRejectedValueOnce(new Error("response lost"))
    .mockResolvedValue({ ...schedule, recipient_email: returned, password: "replayed-password" } as never);
  mount();
  fireEvent.click(await screen.findByRole("button", { name: "Schedule Weekly summary by email" }));
  fireEvent.change(screen.getByLabelText("Send to"), { target: { value: submitted } });
  fireEvent.click(screen.getByRole("button", { name: "Schedule" }));
  await screen.findByText(KEYED_WRITE_UNKNOWN);
  fireEvent.click(screen.getByRole("button", { name: "Schedule" }));
  expect(await screen.findByText(`Links go to ${returned}.`)).toBeTruthy();
  expect(screen.queryByText(/This schedule was already created for/)).toBeNull();
  expect(create.mock.calls[0][2]).toEqual(create.mock.calls[1][2]);
});

it.each([404, 409])("does not call a fresh key a replay after an unknown outcome and %s", async (status) => {
  const create = vi.spyOn(api, "createReportSchedule")
    .mockRejectedValueOnce(new Error("response lost"))
    .mockRejectedValueOnce(new ApiError(status, "spent key", undefined, true))
    .mockResolvedValue({ ...schedule, password: "created-password" } as never);
  mount();
  fireEvent.click(await screen.findByRole("button", { name: "Schedule Weekly summary by email" }));
  fireEvent.change(screen.getByLabelText("Send to"), { target: { value: "different@example.com" } });
  fireEvent.click(screen.getByRole("button", { name: "Schedule" }));
  await screen.findByText(KEYED_WRITE_UNKNOWN);
  fireEvent.click(screen.getByRole("button", { name: "Schedule" }));
  await screen.findByText(SCHEDULE_CREATE_FAILED);
  fireEvent.click(screen.getByRole("button", { name: "Schedule" }));
  expect(await screen.findByText("created-password")).toBeTruthy();
  expect(screen.queryByText(/This schedule was already created for/)).toBeNull();
  expect(create.mock.calls[0][2]).toEqual(create.mock.calls[1][2]);
  expect(create.mock.calls[1][2]).not.toEqual(create.mock.calls[2][2]);
});

it.each([new Error("response lost"), new ApiError(502, "proxy"), new ApiError(400, "refused")])("describes the replacement outcome honestly (%s)", async (error) => {
  vi.spyOn(api, "replaceReportSchedulePassword").mockRejectedValue(error);
  mount([{ ...schedule, last_status: "Recipient changed. Set a new password to resume sending." }]);
  expect(await screen.findByText(/Recipient changed\. Set a new password to resume sending\./)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "New password for Weekly summary" }));
  fireEvent.click(screen.getByRole("button", { name: "Replace password" }));
  expect(await screen.findByText(error instanceof ApiError && error.status < 500 ? SCHEDULE_PASSWORD_REPLACE_FAILED : UNCONFIRMED_WRITE_MESSAGE)).toBeTruthy();
  if (!(error instanceof ApiError) || error.status >= 500) {
    expect(screen.getByText(SCHEDULE_PASSWORD_RETRY_NOTE)).toBeTruthy();
    await waitFor(() => expect(api.listReportSchedules).toHaveBeenCalledTimes(2));
  }
});

it.each(["templates", "schedules"])("shows a failed %s read with retry instead of an empty state", async (list) => {
  mount([schedule], list);
  const read = list === "templates" ? api.listReportTemplates : api.listReportSchedules;
  const message = sectionReadError(list === "templates" ? "your saved reports" : "your email schedules");
  expect(await screen.findByText(message)).toBeTruthy();
  expect(screen.queryByText(list === "templates" ? /Build a report, then save it here/ : /Schedule a saved report and a fresh/)).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  await waitFor(() => expect(screen.queryByText(message)).toBeNull());
  expect(read).toHaveBeenCalledTimes(2);
});

it("restores and locks every submitted create field while replaying the original body", async () => {
  const user = userEvent.setup({ pointerEventsCheck: 0 });
  // After the request/draft split, replay equality cannot detect a draft write while unknown.
  // Read the retained entry by its owner endpoint; cleanup assigns fields undefined.
  const retainedAttempts = vi.spyOn(Map.prototype, "set");
  const create = vi.spyOn(api, "createReportSchedule").mockRejectedValueOnce(new Error("response lost"))
    .mockResolvedValue({ ...schedule, password: "recovered" } as never);
  mount();
  await user.click(await screen.findByRole("button", { name: "Schedule Weekly summary by email" }));
  await user.type(screen.getByLabelText("Send to"), " original@example.com ");
  await user.selectOptions(screen.getByLabelText("Cadence"), "weekly");
  await user.click(screen.getByRole("button", { name: "Schedule" }));
  await screen.findByText(SCHEDULE_CREATE_RETRY_NOTE);
  const attempt = retainedAttempts.mock.calls.find(([key]) => typeof key === "string" && key.endsWith("report-schedules/template\u0000attempt"))?.[1];
  expect(attempt).toMatchObject({ email: " original@example.com ", cadence: "weekly" });
  expect(screen.getByLabelText("Send to").matches(":disabled")).toBe(true);
  expect(screen.getByLabelText("Cadence").matches(":disabled")).toBe(true);
  await user.click(screen.getByRole("button", { name: "Close" }));
  await user.click(screen.getByRole("button", { name: "Schedule Weekly summary by email" }));
  expect(screen.getByLabelText("Send to")).toHaveProperty("value", "original@example.com");
  expect(screen.getByLabelText("Cadence")).toHaveProperty("value", "weekly");
  expect(screen.getByLabelText("Send to").matches(":disabled")).toBe(true);
  expect(screen.getByLabelText("Cadence").matches(":disabled")).toBe(true);
  // Even a programmatic change cannot change the body paired with the held key.
  fireEvent.change(screen.getByLabelText("Send to"), { target: { value: "changed@example.com" } });
  fireEvent.change(screen.getByLabelText("Cadence"), { target: { value: "monthly" } });
  expect(screen.getByLabelText("Send to")).toHaveProperty("value", "original@example.com");
  expect(screen.getByLabelText("Cadence")).toHaveProperty("value", "weekly");
  // The reopened fields use the trimmed frozen request; closing must not overwrite the raw draft.
  await user.click(screen.getByRole("button", { name: "Close" }));
  const draftAfterUnknownClose = { email: attempt.email, cadence: attempt.cadence };
  await user.click(screen.getByRole("button", { name: "Schedule Weekly summary by email" }));
  await user.click(screen.getByRole("button", { name: "Schedule" }));
  await screen.findByText("recovered");
  expect(create.mock.calls[1]).toEqual(create.mock.calls[0]);
  expect(create.mock.calls[0][1]).toEqual({ template_id: "template", recipient_email: "original@example.com", cadence: "weekly", shows_password: true });
  expect(draftAfterUnknownClose).toEqual({ email: " original@example.com ", cadence: "weekly" });
  expect(attempt).toMatchObject({ key: undefined, firstRequest: undefined, email: undefined, cadence: undefined, unknown: false });
  await user.click(screen.getByRole("button", { name: "Done" }));
  await user.click(screen.getByRole("button", { name: "Schedule Weekly summary by email" }));
  expect(screen.getByLabelText("Send to")).toHaveProperty("value", "");
  expect(screen.getByLabelText("Cadence")).toHaveProperty("value", "monthly");
  expect(screen.getByLabelText("Send to").matches(":disabled")).toBe(false);
});

it("does not classify a definite replacement refusal from its rendered message", async () => {
  vi.spyOn(api, "replaceReportSchedulePassword").mockRejectedValue(new ApiError(400, UNCONFIRMED_WRITE_MESSAGE));
  mount();
  fireEvent.click(await screen.findByRole("button", { name: "New password for Weekly summary" }));
  fireEvent.click(screen.getByRole("button", { name: "Replace password" }));
  await screen.findByText(SCHEDULE_PASSWORD_REPLACE_FAILED);
  expect(screen.queryByText(SCHEDULE_PASSWORD_RETRY_NOTE)).toBeNull();
});

it.each([404, 409])("drops the retained draft and field lock after a spent create key (%s)", async (status) => {
  const create = vi.spyOn(api, "createReportSchedule")
    .mockRejectedValueOnce(new Error("response lost"))
    .mockRejectedValueOnce(new ApiError(status, "spent key", undefined, true))
    .mockResolvedValue({ ...schedule, password: "fresh" } as never);
  mount();
  fireEvent.click(await screen.findByRole("button", { name: "Schedule Weekly summary by email" }));
  fireEvent.change(screen.getByLabelText("Send to"), { target: { value: "original@example.com" } });
  fireEvent.change(screen.getByLabelText("Cadence"), { target: { value: "weekly" } });
  fireEvent.click(screen.getByRole("button", { name: "Schedule" }));
  await screen.findByText(SCHEDULE_CREATE_RETRY_NOTE);
  fireEvent.click(screen.getByRole("button", { name: "Schedule" }));
  await screen.findByText(SCHEDULE_CREATE_FAILED);
  expect(screen.getByLabelText("Send to").matches(":disabled")).toBe(false);
  fireEvent.click(screen.getByRole("button", { name: "Close" }));
  fireEvent.click(screen.getByRole("button", { name: "Schedule Weekly summary by email" }));
  expect(screen.getByLabelText("Send to")).toHaveProperty("value", "");
  expect(screen.getByLabelText("Cadence")).toHaveProperty("value", "monthly");
  expect(screen.queryByText(SCHEDULE_CREATE_RETRY_NOTE)).toBeNull();
  fireEvent.change(screen.getByLabelText("Send to"), { target: { value: "fresh@example.com" } });
  fireEvent.click(screen.getByRole("button", { name: "Schedule" }));
  await screen.findByText("fresh");
  expect(create.mock.calls[0][2]).toEqual(create.mock.calls[1][2]);
  expect(create.mock.calls[1][2]).not.toEqual(create.mock.calls[2][2]);
  expect(create.mock.calls[2][1]).toEqual({ template_id: "template", recipient_email: "fresh@example.com", cadence: "monthly", shows_password: true });
});

it.each([
  "Set a password to resume sending this schedule.",
  "Recipient changed. Set a new password to resume sending.",
  "template or person no longer exists",
])("shows the canonical backend schedule status verbatim (%s)", async (last_status) => {
  mount([{ ...schedule, active: true, password_set: false, last_status }]);
  const row = await screen.findByText((text) => text.includes(` · last: ${last_status}`));
  expect(row.textContent).toBe(`Weekly → recipient@example.com · paused · last: ${last_status}`);
});

it.each(["Paused: creator no longer has access.", "Paused: the person is being deleted."])("preserves the server access/erasure explanation without a password (%s)", async (last_status) => {
  mount([{ ...schedule, active: false, password_set: false, last_status }]);
  expect(await screen.findByText(new RegExp(last_status.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")))).toBeTruthy();
});

it.each([["create", "family"], ["replace", "family"], ["create", "session"], ["replace", "session"], ["create", "roundtrip"], ["replace", "roundtrip"]] as const)("does not show a late %s password after a %s change", async (action, changed) => {
  let resolve!: (result: never) => void;
  const write = vi.spyOn(api, action === "create" ? "createReportSchedule" : "replaceReportSchedulePassword")
    .mockImplementation(() => new Promise<never>((done) => { resolve = done; }));
  const rerender = mount();
  if (action === "create") {
    fireEvent.click(await screen.findByRole("button", { name: "Schedule Weekly summary by email" }));
    fireEvent.change(screen.getByLabelText("Send to"), { target: { value: "recipient@example.com" } });
    fireEvent.click(screen.getByRole("button", { name: "Schedule" }));
  } else {
    fireEvent.click(await screen.findByRole("button", { name: "New password for Weekly summary" }));
    fireEvent.click(screen.getByRole("button", { name: "Replace password" }));
  }
  await waitFor(() => expect(write).toHaveBeenCalledTimes(1));
  if (changed === "session") auth.id = "other-user";
  else unit.id = "other-family";
  rerender();
  if (changed === "roundtrip") { unit.id = "family"; rerender(); }
  await act(async () => resolve({ ...schedule, password: "old-family-password" } as never));
  expect(screen.queryByText("old-family-password")).toBeNull();
});

it.each(["family", "session"])("clears a revealed password after a %s change", async (changed) => {
  vi.spyOn(api, "replaceReportSchedulePassword").mockResolvedValue({ password: "shown-password" });
  const rerender = mount();
  fireEvent.click(await screen.findByRole("button", { name: "New password for Weekly summary" }));
  fireEvent.click(screen.getByRole("button", { name: "Replace password" }));
  expect(await screen.findByText("shown-password")).toBeTruthy();
  if (changed === "family") unit.id = "other-family";
  else auth.id = "other-user";
  rerender();
  expect(screen.queryByText("shown-password")).toBeNull();
});

it("retires the old family's create dialog and its late callbacks", async () => {
  let resolveFirst!: (result: never) => void;
  let resolveSecond!: (result: never) => void;
  const create = vi.spyOn(api, "createReportSchedule")
    .mockImplementationOnce(() => new Promise<never>((done) => { resolveFirst = done; }))
    .mockImplementationOnce(() => new Promise<never>((done) => { resolveSecond = done; }));
  const rerender = mount();
  fireEvent.click(await screen.findByRole("button", { name: "Schedule Weekly summary by email" }));
  fireEvent.change(screen.getByLabelText("Send to"), { target: { value: "first@example.com" } });
  fireEvent.click(screen.getByRole("button", { name: "Schedule" }));
  await waitFor(() => expect(create).toHaveBeenCalledTimes(1));
  unit.id = "other-family";
  rerender();
  await screen.findByText("Email schedules");
  expect(screen.queryByRole("dialog")).toBeNull();
  fireEvent.click(await screen.findByRole("button", { name: "Schedule Weekly summary by email" }));
  fireEvent.change(screen.getByLabelText("Send to"), { target: { value: "second@example.com" } });
  fireEvent.click(screen.getByRole("button", { name: "Schedule" }));
  await waitFor(() => expect(create).toHaveBeenCalledTimes(2));
  await act(async () => resolveFirst({ ...schedule, password: "first-secret" } as never));
  expect(screen.queryByText("first-secret")).toBeNull();
  expect(screen.getByRole("dialog")).toBeTruthy();
  expect(screen.getByRole("button", { name: "Schedule" })).toHaveProperty("disabled", true);
  await act(async () => resolveSecond({ ...schedule, recipient_email: "second@example.com", password: "second-secret" } as never));
  expect(await screen.findByText("second-secret")).toBeTruthy();
});

it("retires a password replacement confirmation on a family switch", async () => {
  const replace = vi.spyOn(api, "replaceReportSchedulePassword").mockResolvedValue({ password: "secret" });
  const rerender = mount();
  fireEvent.click(await screen.findByRole("button", { name: "New password for Weekly summary" }));
  expect(screen.getByRole("dialog", { name: "Replace the password?" })).toBeTruthy();
  unit.id = "other-family";
  rerender();
  await screen.findByText("Email schedules");
  expect(screen.queryByRole("dialog", { name: "Replace the password?" })).toBeNull();
  expect(replace).not.toHaveBeenCalled();
});

it("preserves a later create's frozen retry after leaving the page mid-send", async () => {
  let resolveFirst!: (result: never) => void;
  const create = vi.spyOn(api, "createReportSchedule")
    .mockImplementationOnce(() => new Promise<never>((resolve) => { resolveFirst = resolve; }))
    .mockRejectedValueOnce(new NetworkError(UNCONFIRMED_WRITE_MESSAGE))
    .mockResolvedValue({ ...schedule, recipient_email: "later@example.com", password: "recovered-current-password" } as never);
  const nav = mountRouted([]);
  fireEvent.click(await screen.findByRole("button", { name: "Schedule Weekly summary by email" }));
  fireEvent.change(screen.getByLabelText("Send to"), { target: { value: "recipient@example.com" } });
  fireEvent.click(screen.getByRole("button", { name: "Schedule" }));
  await waitFor(() => expect(create).toHaveBeenCalledTimes(1));
  const firstKey = create.mock.calls[0][2]?.idempotencyKey;
  await nav.leave(true);
  await nav.back();
  fireEvent.click(await screen.findByRole("button", { name: "Schedule Weekly summary by email" }));
  const submit = screen.getByRole("button", { name: "Schedule" });
  expect(submit).toHaveProperty("disabled", true);
  expect(screen.getByRole("dialog").getAttribute("aria-busy")).toBe("true");
  fireEvent.submit(submit.closest("form")!);
  expect(create).toHaveBeenCalledTimes(1);
  await act(async () => resolveFirst({ ...schedule, password: "first-password" } as never));
  expect(await screen.findByText("first-password")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Done" }));
  fireEvent.click(screen.getByRole("button", { name: "Schedule Weekly summary by email" }));
  fireEvent.change(screen.getByLabelText("Send to"), { target: { value: "later@example.com" } });
  fireEvent.click(screen.getByRole("button", { name: "Schedule" }));
  await screen.findByText(SCHEDULE_CREATE_RETRY_NOTE);
  const laterKey = create.mock.calls[1][2]?.idempotencyKey;
  const laterBody = { ...create.mock.calls[1][1] };
  expect(laterKey).toMatch(/^[a-f0-9]{32}$/);
  expect(laterKey).not.toBe(firstKey);
  expect(laterBody).toEqual({ template_id: "template", recipient_email: "later@example.com", cadence: "monthly", shows_password: true });
  fireEvent.click(screen.getByRole("button", { name: "Schedule" }));
  expect(await screen.findByText("recovered-current-password")).toBeTruthy();
  expect(create).toHaveBeenCalledTimes(3);
  expect(create.mock.calls[2][2]?.idempotencyKey).toBe(laterKey);
  expect(create.mock.calls[2][1]).toEqual(laterBody);
});

it("a reopened pending dialog cannot submit and recovers when the first create settles", async () => {
  let rejectFirst!: (error: Error) => void;
  const create = vi.spyOn(api, "createReportSchedule")
    .mockImplementationOnce(() => new Promise<never>((_resolve, reject) => { rejectFirst = reject; }))
    .mockResolvedValue({ ...schedule, password: "recovered-password" } as never);
  const nav = mountRouted([]);
  fireEvent.click(await screen.findByRole("button", { name: "Schedule Weekly summary by email" }));
  fireEvent.change(screen.getByLabelText("Send to"), { target: { value: "recipient@example.com" } });
  fireEvent.change(screen.getByLabelText("Cadence"), { target: { value: "weekly" } });
  fireEvent.click(screen.getByRole("button", { name: "Schedule" }));
  await waitFor(() => expect(create).toHaveBeenCalledTimes(1));
  const firstBody = { ...create.mock.calls[0][1] };
  const firstKey = create.mock.calls[0][2]?.idempotencyKey;
  await nav.leave(true);
  await nav.back();
  fireEvent.click(await screen.findByRole("button", { name: "Schedule Weekly summary by email" }));
  const submit = screen.getByRole("button", { name: "Schedule" });
  expect(submit).toHaveProperty("disabled", true);
  expect(screen.getByRole("dialog").getAttribute("aria-busy")).toBe("true");
  expect(screen.getByLabelText("Send to").matches(":disabled")).toBe(true);
  expect(screen.getByLabelText("Cadence").matches(":disabled")).toBe(true);
  fireEvent.submit(submit.closest("form")!);
  expect(create).toHaveBeenCalledTimes(1);
  await act(async () => rejectFirst(new NetworkError(UNCONFIRMED_WRITE_MESSAGE)));
  await screen.findByText(SCHEDULE_CREATE_RETRY_NOTE);
  expect(screen.getByRole("dialog").getAttribute("aria-busy")).toBe("false");
  expect(screen.getByRole("button", { name: "Schedule" })).toHaveProperty("disabled", false);
  fireEvent.click(screen.getByRole("button", { name: "Schedule" }));
  expect(await screen.findByText("recovered-password")).toBeTruthy();
  expect(create).toHaveBeenCalledTimes(2);
  expect(create.mock.calls[1][2]?.idempotencyKey).toBe(firstKey);
  expect(create.mock.calls[1][1]).toEqual(firstBody);
});

// --- Reviewed templates (the builder's review consumer) ----------------------
describe("reviewed templates", () => {
  const preview = () => vi.spyOn(api, "previewReport").mockImplementation(async (_f, _m, body) => ({
    review_token: "receipt-1", review_expires_at: "2026-11-01T12:10:00Z",
    report: { member_name: "Example person", generated_at: "2026-11-01T12:00:00Z", sections: body.sections ?? [],
      window_days: body.window_days ?? null, records: [], documents: [], hereditary: [] },
  }) as never);

  it("routes Schedule on an unreviewed template to a review and saves only the receipt's scope", async () => {
    const spy = preview();
    const update = vi.spyOn(api, "updateReportTemplate").mockResolvedValue({ ...template, selection_policy_version: "doctor-v1" } as never);
    const createSchedule = vi.spyOn(api, "createReportSchedule");
    mount([], undefined, [{ ...template, selection_policy_version: null } as never]);
    fireEvent.click(await screen.findByRole("button", { name: "Schedule Weekly summary by email" }));
    await waitFor(() => expect(spy).toHaveBeenCalledTimes(1));
    expect(spy.mock.calls[0][2]).toMatchObject({ sections: ["profile"], condition_ids: [], hub_ref: null });
    expect(screen.queryByRole("dialog")).toBeNull();
    fireEvent.click(await screen.findByRole("button", { name: "Continue" }));
    fireEvent.click(await screen.findByRole("button", { name: "Save review to “Weekly summary”" }));
    await waitFor(() => expect(update).toHaveBeenCalledTimes(1));
    expect(update.mock.calls[0].slice(0, 2)).toEqual(["family", "template"]);
    expect(update.mock.calls[0][2]).toMatchObject({ member_id: "person", sections: ["profile"], review_token: "receipt-1" });
    expect(createSchedule).not.toHaveBeenCalled();
  });

  it("a stale receipt on a reviewed save asks for a fresh review and never retries itself", async () => {
    const spy = preview();
    const update = vi.spyOn(api, "updateReportTemplate").mockRejectedValue(
      new ApiError(409, "changed", { code: "report_changed", message: "changed" }, true));
    mount([], undefined, [{ ...template, selection_policy_version: "legacy-safe-v1" } as never]);
    fireEvent.click(await screen.findByRole("button", { name: "Schedule Weekly summary by email" }));
    fireEvent.click(await screen.findByRole("button", { name: "Continue" }));
    fireEvent.click(await screen.findByRole("button", { name: "Save review to “Weekly summary”" }));
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("This report changed. Review it again before sharing.");
    expect(update).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole("button", { name: "Review again" }));
    await waitFor(() => expect(spy).toHaveBeenCalledTimes(2));
    expect(update).toHaveBeenCalledTimes(1);
  });

  it("a reviewed new template carries the receipt; the header save stays unreviewed", async () => {
    preview();
    const create = vi.spyOn(api, "createReportTemplate").mockResolvedValue(template as never);
    mount([]);
    fireEvent.click(await screen.findByRole("button", { name: "Review what your doctor will see" }));
    fireEvent.click(await screen.findByRole("button", { name: "Continue" }));
    const saveButtons = await screen.findAllByRole("button", { name: /Save as template/ });
    fireEvent.click(saveButtons[saveButtons.length - 1]);
    fireEvent.change(await screen.findByLabelText("Name"), { target: { value: "GP pack" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(create).toHaveBeenCalledTimes(1));
    expect(create.mock.calls[0][1]).toMatchObject({ name: "GP pack", review_token: "receipt-1" });
  });
});

// --- Inline recipient validation without changing schedule recovery ----------
describe("schedule recipient validation", () => {
  const AXE = { rules: { "color-contrast": { enabled: false }, region: { enabled: false } } };
  const recipient422 = () => new ApiError(422, "RAW_SENTINEL", [
    { loc: ["body", "recipient_email"], input: "SECRET_SENTINEL", msg: "RAW_SENTINEL", ctx: { reason: "CTX_SENTINEL" } },
  ], true);

  it.each(["enter", "pointer"])("shows recipient errors on %s without a write", async (via) => {
    const user = userEvent.setup();
    const create = vi.spyOn(api, "createReportSchedule").mockResolvedValue({
      ...schedule, password: "created-password",
    } as never);
    mount();
    await user.click(await screen.findByRole("button", { name: "Schedule Weekly summary by email" }));
    const field = screen.getByLabelText("Send to");
    await user.type(field, "not-an-email");
    if (via === "enter") await user.keyboard("{Enter}");
    else await user.click(screen.getByRole("button", { name: "Schedule" }));
    expect(create).not.toHaveBeenCalled();
    expect(field).toBe(document.activeElement);
    expect(field.getAttribute("aria-invalid")).toBe("true");
    expect(screen.getByText("Enter an email address, such as doctor@example.com.")).toBeTruthy();
    expect(document.getElementById(field.getAttribute("aria-describedby")!)?.textContent).toBe(REPORT_RECIPIENT_ERROR);
    await user.clear(field);
    await user.type(field, "recipient@example.com{Enter}");
    await screen.findByText("created-password");
    expect(create).toHaveBeenCalledTimes(1);
  });

  it("serverRecipient422KeepsDraftAndFocus", async () => {
    const user = userEvent.setup();
    const create = vi.spyOn(api, "createReportSchedule")
      .mockRejectedValueOnce(recipient422())
      .mockResolvedValue({ ...schedule, password: "created-password" } as never);
    mount();
    await user.click(await screen.findByRole("button", { name: "Schedule Weekly summary by email" }));
    await user.type(screen.getByLabelText("Send to"), "doctor@example.test");
    fireEvent.change(screen.getByLabelText("Cadence"), { target: { value: "weekly" } });
    await user.click(screen.getByRole("button", { name: "Schedule" }));
    expect(await screen.findByText(REPORT_RECIPIENT_ERROR)).toBeTruthy();
    const field = screen.getByLabelText("Send to");
    await waitFor(() => expect(document.activeElement).toBe(field));
    expect(field.getAttribute("aria-invalid")).toBe("true");
    expect(field).toHaveProperty("value", "doctor@example.test");
    expect(screen.getByLabelText("Cadence")).toHaveProperty("value", "weekly");
    expect(field.matches(":disabled")).toBe(false);
    for (const leak of ["SECRET_SENTINEL", "RAW_SENTINEL", "CTX_SENTINEL"]) expect(document.body.textContent).not.toContain(leak);
    expect(screen.queryByText(SCHEDULE_CREATE_FAILED)).toBeNull();
    await user.clear(field);
    await user.type(field, "gp@example.test{Enter}");
    await screen.findByText("created-password");
    expect(create).toHaveBeenCalledTimes(2);
    // A definite recipient 422 keeps the key (the canonical replay policy is unchanged).
    expect(create.mock.calls[1][2]).toEqual(create.mock.calls[0][2]);
    expect(create.mock.calls[1][1]).toMatchObject({ recipient_email: "gp@example.test", cadence: "weekly" });
  });

  it("unrelated422RemainsFormError", async () => {
    vi.spyOn(api, "createReportSchedule").mockRejectedValue(
      new ApiError(422, "RAW_SENTINEL", [{ loc: ["body", "cadence"], msg: "bad" }], true));
    mount();
    fireEvent.click(await screen.findByRole("button", { name: "Schedule Weekly summary by email" }));
    fireEvent.change(screen.getByLabelText("Send to"), { target: { value: "doctor@example.test" } });
    fireEvent.click(screen.getByRole("button", { name: "Schedule" }));
    expect(await screen.findByText(SCHEDULE_CREATE_FAILED)).toBeTruthy();
    expect(screen.queryByText(REPORT_RECIPIENT_ERROR)).toBeNull();
    expect(screen.getByLabelText("Send to").getAttribute("aria-invalid")).toBeNull();
  });

  it("unknownReplayBypassesNewPreflightAndUsesFrozenBody", async () => {
    const create = vi.spyOn(api, "createReportSchedule")
      .mockRejectedValueOnce(new Error("response lost"))
      .mockRejectedValueOnce(recipient422())
      .mockResolvedValue({ ...schedule, recipient_email: "corrected@example.test", password: "corrected-password" } as never);
    mount();
    // A pre-upgrade client already sent this malformed body; its response was lost.
    preflight.bypass = true;
    fireEvent.click(await screen.findByRole("button", { name: "Schedule Weekly summary by email" }));
    fireEvent.change(screen.getByLabelText("Send to"), { target: { value: "not an email" } });
    fireEvent.click(screen.getByRole("button", { name: "Schedule" }));
    await screen.findByText(KEYED_WRITE_UNKNOWN);
    fireEvent.click(screen.getByRole("button", { name: "Close" }));
    preflight.bypass = false;
    fireEvent.click(screen.getByRole("button", { name: "Schedule Weekly summary by email" }));
    expect(screen.getByLabelText("Send to")).toHaveProperty("value", "not an email");
    expect(screen.getByLabelText("Send to").matches(":disabled")).toBe(true);
    // Schedule replays the frozen body and key although today's preflight would refuse it.
    fireEvent.click(screen.getByRole("button", { name: "Schedule" }));
    await waitFor(() => expect(create).toHaveBeenCalledTimes(2));
    expect(create.mock.calls[1]).toEqual(create.mock.calls[0]);
    expect(create.mock.calls[0][1]).toMatchObject({ recipient_email: "not an email" });
    // DossierMD's own recipient 422 unlocks the draft and focuses its inline error.
    expect(await screen.findByText(REPORT_RECIPIENT_ERROR)).toBeTruthy();
    const field = screen.getByLabelText("Send to");
    await waitFor(() => expect(document.activeElement).toBe(field));
    expect(field.matches(":disabled")).toBe(false);
    expect(field).toHaveProperty("value", "not an email");
    fireEvent.change(field, { target: { value: "corrected@example.test" } });
    fireEvent.click(screen.getByRole("button", { name: "Schedule" }));
    await screen.findByText("corrected-password");
    expect(create).toHaveBeenCalledTimes(3);
    expect(create.mock.calls[2][1]).toEqual({
      template_id: "template", recipient_email: "corrected@example.test", cadence: "monthly", shows_password: true,
    });
    expect(create.mock.calls[2][2]).toEqual(create.mock.calls[0][2]);
  });

  it("a malformed correction after a definite refusal is preflighted under the same key", async () => {
    const create = vi.spyOn(api, "createReportSchedule")
      .mockRejectedValueOnce(new ApiError(422, "refused", undefined, true))
      .mockResolvedValue({ ...schedule, password: "created-password" } as never);
    mount();
    fireEvent.click(await screen.findByRole("button", { name: "Schedule Weekly summary by email" }));
    fireEvent.change(screen.getByLabelText("Send to"), { target: { value: "first@example.test" } });
    fireEvent.click(screen.getByRole("button", { name: "Schedule" }));
    await screen.findByText(SCHEDULE_CREATE_FAILED);
    fireEvent.change(screen.getByLabelText("Send to"), { target: { value: "doctor@" } });
    fireEvent.click(screen.getByRole("button", { name: "Schedule" }));
    expect(await screen.findByText(REPORT_RECIPIENT_ERROR)).toBeTruthy();
    expect(create).toHaveBeenCalledTimes(1);
  });

  describe("with the real RecipientEmailField and Combobox", () => {
    const provider = { id: "p1", name: "Dr Amina 長谷川", specialty: "General practice", email: "amina@clinic.example" };
    function mountReal() {
      fieldMode.real = true;
      vi.spyOn(api, "listCareProviders").mockResolvedValue(historyPageOf([provider]) as never);
      mount();
    }

    it("Enter picks a saved contact without submitting; the next Enter submits", async () => {
      const user = userEvent.setup();
      const create = vi.spyOn(api, "createReportSchedule").mockResolvedValue({
        ...schedule, recipient_email: provider.email, password: "created-password",
      } as never);
      mountReal();
      await user.click(await screen.findByRole("button", { name: "Schedule Weekly summary by email" }));
      const field = screen.getByRole("combobox", { name: "Send to" });
      await user.type(field, "Amina");
      expect(await screen.findByRole("option", { name: /amina@clinic\.example/ })).toBeTruthy();
      await user.keyboard("{ArrowDown}{Enter}");
      expect(field).toHaveProperty("value", provider.email);
      expect(create).not.toHaveBeenCalled();
      await user.keyboard("{Enter}");
      await screen.findByText("created-password");
      expect(create).toHaveBeenCalledTimes(1);
      expect(create.mock.calls[0][1]).toMatchObject({ recipient_email: provider.email });
    });

    it("Escape closes the suggestions before the dialog", async () => {
      const user = userEvent.setup();
      mountReal();
      await user.click(await screen.findByRole("button", { name: "Schedule Weekly summary by email" }));
      await user.type(screen.getByRole("combobox", { name: "Send to" }), "ami");
      expect(await screen.findByRole("listbox")).toBeTruthy();
      await user.keyboard("{Escape}");
      expect(screen.queryByRole("listbox")).toBeNull();
      expect(screen.getByRole("dialog")).toBeTruthy();
    });

    it("associates and focuses the server's inline error on the real combobox, with no axe violations", async () => {
      const user = userEvent.setup();
      const create = vi.spyOn(api, "createReportSchedule")
        .mockRejectedValueOnce(recipient422())
        .mockResolvedValue({ ...schedule, password: "created-password" } as never);
      mountReal();
      await user.click(await screen.findByRole("button", { name: "Schedule Weekly summary by email" }));
      const field = screen.getByRole("combobox", { name: "Send to" });
      await user.type(field, "doctor@example.test{Enter}");
      expect(await screen.findByText(REPORT_RECIPIENT_ERROR)).toBeTruthy();
      await waitFor(() => expect(document.activeElement).toBe(field));
      expect(field.getAttribute("aria-invalid")).toBe("true");
      expect(document.getElementById(field.getAttribute("aria-describedby")!)?.textContent).toBe(REPORT_RECIPIENT_ERROR);
      expect((await axe.run(screen.getByRole("dialog"), AXE)).violations).toEqual([]);
      await user.clear(field);
      await user.type(field, "gp@example.test");
      expect(screen.queryByText(REPORT_RECIPIENT_ERROR)).toBeNull();
      expect(field.getAttribute("aria-invalid")).toBeNull();
      expect((await axe.run(screen.getByRole("dialog"), AXE)).violations).toEqual([]);
      await user.keyboard("{Enter}");
      await screen.findByText("created-password");
      expect(create).toHaveBeenCalledTimes(2);
      axe.teardown();
    });
  });
});

describe("device-sealed schedules (ADR-0061)", () => {
  it("creates the schedule with no keys, then sets its password bound to the new schedule's id", async () => {
    sealing.on = true;
    const reseal = vi.fn(async () => "ABCD-EFGH-JKLM");
    sealing.reseal = reseal;
    const create = vi.spyOn(api, "createReportSchedule").mockResolvedValue({ ...schedule, id: "new-schedule", sealed: true, password: null } as never);
    mount([]);
    fireEvent.click(await screen.findByRole("button", { name: "Schedule Weekly summary by email" }));
    fireEvent.change(screen.getByLabelText("Send to"), { target: { value: "recipient@example.com" } });
    fireEvent.click(screen.getByRole("button", { name: "Schedule" }));
    expect(await screen.findByText("ABCD-EFGH-JKLM")).toBeTruthy();
    expect(create.mock.calls[0][1]).not.toHaveProperty("sealed_keys");
    expect(reseal).toHaveBeenCalledWith("family", "new-schedule");
  });

  it("shows no password and asks for a new one when the bind fails", async () => {
    sealing.on = true;
    sealing.reseal = async () => {
      throw new ApiError(422, "invalid", { code: "schedule_key_invalid" }, true);
    };
    vi.spyOn(api, "createReportSchedule").mockResolvedValue({ ...schedule, sealed: true, password: null } as never);
    mount([{ ...schedule, sealed: true } as typeof schedule]);
    fireEvent.click(await screen.findByRole("button", { name: "Schedule Weekly summary by email" }));
    fireEvent.change(screen.getByLabelText("Send to"), { target: { value: "recipient@example.com" } });
    fireEvent.click(screen.getByRole("button", { name: "Schedule" }));
    expect(await screen.findByText("This schedule needs a new password before it can send again.")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Done" })).toBeNull();
    expect(screen.getByRole("button", { name: "New password for Weekly summary" })).toBeTruthy();
  });
});
