import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
vi.unmock("@/lib/api");
import { establishSession } from "@/lib/browserSession.apiTestSupport";
import { LOCAL_PHI_CLEARED_EVENT } from "@/lib/api";
import { fetchUrl } from "@/test/fetchUrl";
import { fictionalMember, fictionalOther, commonReads } from "@/test/createRetrySupport";
import { AddEventDialog } from "./AddEventDialog";
import { AddMemberDialog } from "./AddMemberDialog";
import { IntakeDialog } from "./IntakeDialog";
import { MemberForm } from "./GettingStartedWizard";

vi.mock("@/providers/AuthProvider", () => ({ useAuth: () => ({ user: { id: "u1" } }) }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
const json = (body: unknown) => new Response(JSON.stringify(body), { status: 201, headers: { "Content-Type": "application/json" } });
let wire: Array<{ path: string; key: string; body: string }>;
let saved: Map<string, unknown>;
let lostMember: string;
let held: ((response: Response) => void) | undefined;
let hold: boolean;
let extraReads: Record<string, unknown>;
let invalidRecurrenceMember: string | undefined;
beforeEach(async () => {
  vi.useFakeTimers({ toFake: ["Date"] }); vi.setSystemTime(new Date("2026-10-16T12:00:00Z"));
  await establishSession({ access_token: "fictional-access" });
  extraReads = {}; wire = []; saved = new Map(); lostMember = "m2"; hold = false; held = undefined; invalidRecurrenceMember = undefined;
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = fetchUrl(input).pathname;
    if (init?.method !== "POST") {
      if (path in extraReads) return json(extraReads[path]);
      if (path in commonReads) return json(commonReads[path]);
      throw new Error(`Unmatched fixture: ${path}`);
    }
    const body = String(init.body), parsed = JSON.parse(body), key = new Headers(init.headers).get("Idempotency-Key") ?? "";
    wire.push({ path, key, body });
    if (parsed.member_id === invalidRecurrenceMember && parsed.recurrence_interval === 0) {
      return new Response(JSON.stringify({ detail: "recurrence_interval must be positive" }),
        { status: 422, headers: { "Content-Type": "application/json" } });
    }
    const identity = key || `unkeyed-${wire.length}`;
    const first = !saved.has(identity);
    if (first) saved.set(identity, { id: `saved-${saved.size + 1}`, ...parsed });
    if (hold) return new Promise<Response>((resolve) => { held = resolve; });
    if (first && (parsed.member_id === lostMember || path.endsWith("/members") || path.endsWith("/intake-submissions"))) throw new TypeError("Fictional response lost after commit");
    return json(saved.get(identity));
  }));
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); vi.useRealTimers(); localStorage.clear(); });
function mount(view: React.ReactElement) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  const wrap = (ui: React.ReactElement) => <QueryClientProvider client={client}><MemoryRouter>{ui}</MemoryRouter></QueryClientProvider>;
  const rendered = render(wrap(view));
  return { ...rendered, replace: (ui: React.ReactElement) => rendered.rerender(wrap(ui)) };
}
const eventView = (familyId = "f1", onSaved = vi.fn()) => <AddEventDialog familyId={familyId} members={[fictionalMember, fictionalOther]} open hideTrigger defaultMemberId="m1" defaultType="class" allowMultipleMembers onSaved={onSaved} />;
async function book() {
  fireEvent.click(screen.getByRole("checkbox", { name: fictionalOther.display_name }));
  fireEvent.change(screen.getByLabelText("Title"), { target: { value: "Fictional Pilates" } });
  fireEvent.change(screen.getByLabelText("Date"), { target: { value: "2026-10-20" } });
  fireEvent.click(screen.getByRole("button", { name: "Schedule" }));
  await screen.findByRole("alert");
}
it("people/class-booking retries only the unconfirmed child with its captured body and key", async () => {
  const done = vi.fn(); mount(eventView("f1", done)); await book();
  expect(saved.size).toBe(2); expect(wire).toHaveLength(2);
  expect(new Set(wire.map((w) => w.key)).size).toBe(2);
  expect((screen.getByLabelText("Title") as HTMLInputElement).closest("fieldset")?.disabled).toBe(true);
  fireEvent.click(screen.getByRole("button", { name: "Retry" }));
  await waitFor(() => expect(done).toHaveBeenCalledTimes(1));
  expect(wire).toHaveLength(3); expect(wire[2]).toEqual(wire[1]); expect(saved.size).toBe(2);
});
it("people/class-booking retains its children when hidden and reopened", async () => {
  const view = mount(eventView()); await book();
  fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
  await screen.findByText("This save hasn't been confirmed. Leave this form?");
  fireEvent.click(screen.getByRole("button", { name: "Leave form" }));
  view.replace(<AddEventDialog familyId="f1" members={[fictionalMember, fictionalOther]} open={false} hideTrigger defaultMemberId="m1" defaultType="class" allowMultipleMembers />);
  view.replace(eventView());
  await screen.findByRole("alert");
  fireEvent.click(screen.getByRole("button", { name: "Retry" }));
  await waitFor(() => expect(wire).toHaveLength(3)); expect(wire[2]).toEqual(wire[1]);
});
it.each(["m1", "m2"])("people/class-booking corrects a refused child (%s) without replacing keys or confirmed children", async (member) => {
  invalidRecurrenceMember = member; lostMember = "";
  const done = vi.fn(); mount(eventView("f1", done));
  fireEvent.click(screen.getByText("Repeat & details"));
  fireEvent.click(screen.getByRole("switch", { name: "Repeats" }));
  fireEvent.change(screen.getByLabelText("Interval"), { target: { value: "0" } });
  fireEvent.click(screen.getByRole("checkbox", { name: fictionalOther.display_name }));
  fireEvent.change(screen.getByLabelText("Title"), { target: { value: "Fictional Pilates" } });
  fireEvent.change(screen.getByLabelText("Date"), { target: { value: "2026-10-20" } });
  // Exercise the server's 422 path through the real submit handler.
  fireEvent.submit(screen.getByRole("button", { name: "Schedule" }).closest("form")!);
  await screen.findByRole("alert");
  const refused = wire.find((w) => JSON.parse(w.body).member_id === member)!;
  expect(screen.getByLabelText("Interval").closest("fieldset")).toHaveProperty("disabled", false);
  fireEvent.change(screen.getByLabelText("Interval"), { target: { value: "2" } });
  fireEvent.click(screen.getByRole("button", { name: "Schedule" }));
  await waitFor(() => expect(done).toHaveBeenCalledTimes(1));
  expect(wire).toHaveLength(3);
  const corrected = wire.filter((w) => JSON.parse(w.body).member_id === member);
  expect(corrected).toHaveLength(2);
  expect(corrected[1].key).toBe(refused.key);
  expect(JSON.parse(corrected[1].body)).toEqual({ ...JSON.parse(refused.body), recurrence_interval: 2 });
  expect(saved.size).toBe(2);
});
it("people/event family replacement and teardown cannot publish an old acknowledgement", async () => {
  hold = true; const done = vi.fn(); const view = mount(eventView("f1", done));
  fireEvent.change(screen.getByLabelText("Title"), { target: { value: "Fictional event" } });
  fireEvent.change(screen.getByLabelText("Date"), { target: { value: "2026-10-20" } });
  fireEvent.click(screen.getByRole("button", { name: "Schedule" }));
  await waitFor(() => expect(wire).toHaveLength(1));
  view.replace(eventView("f2", done));
  await act(async () => { window.dispatchEvent(new Event(LOCAL_PHI_CLEARED_EVENT)); held!(json({ id: "old-event" })); });
  expect(done).not.toHaveBeenCalled(); expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
  expect((screen.getByLabelText("Title") as HTMLInputElement).value).toBe("");
});
it("people/tree-member-relationship keeps server-owned relationship and cause of death in one frozen create", async () => {
  mount(<AddMemberDialog familyId="f1" members={[fictionalMember]} open hideTrigger />);
  fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Fictional parent" } });
  fireEvent.change(screen.getByLabelText("Relationship"), { target: { value: "Father" } });
  // Nobody is preselected as "Of".
  fireEvent.change(screen.getByLabelText("Of"), { target: { value: fictionalMember.id } });
  fireEvent.change(screen.getByLabelText(/^Date of birth/), { target: { value: "1950-05-06" } });
  fireEvent.click(screen.getByRole("switch", { name: "Deceased" }));
  fireEvent.change(screen.getByLabelText(/^Cause of death/), { target: { value: "Fictional condition" } });
  fireEvent.click(screen.getByRole("checkbox", { name: /I'm recording health information/ }));
  fireEvent.click(screen.getByRole("button", { name: "Add person" }));
  await screen.findByRole("alert"); fireEvent.click(screen.getByRole("button", { name: "Retry" }));
  await waitFor(() => expect(wire).toHaveLength(2));
  expect(wire[1]).toEqual(wire[0]); expect(saved.size).toBe(1);
  expect(JSON.parse(wire[0].body).relationship).toMatchObject({ other_member_id: "m1" });
  expect(JSON.parse(wire[0].body).cause_of_death).toBe("Fictional condition");
  expect(wire.every((w) => w.path.endsWith("/members"))).toBe(true);
});
it("people/onboarding freezes the member and its server-owned relationship together", async () => {
  const done = vi.fn(); mount(<MemberForm familyId="f1" self={fictionalMember} onDone={done} />);
  fireEvent.change(screen.getByLabelText("Their name"), { target: { value: "Fictional relative" } });
  // A deliberate choice — the step no longer preselects Father.
  fireEvent.change(screen.getByLabelText("Relationship to you"), { target: { value: "Father" } });
  fireEvent.click(screen.getByRole("button", { name: /Save/ }));
  await screen.findByRole("alert"); fireEvent.click(screen.getByRole("button", { name: "Retry" }));
  await waitFor(() => expect(done).toHaveBeenCalledTimes(1));
  expect(wire).toHaveLength(2); expect(wire[1]).toEqual(wire[0]); expect(saved.size).toBe(1);
  expect(JSON.parse(wire[0].body).relationship).toMatchObject({ other_member_id: "m1" });
});

it("people/local-intake retains the real wizard review and answers while hidden", async () => {
  extraReads["/api/families/f1/intake-catalog"] = { version: 1, groups: [{ key: "demographics", label: "About you", kind: "fields", questions: [
    { id: "sex", group: "demographics", kind: "choice", label: "Sex at birth", optional: true, options: [{ value: "female", label: "Female" }] },
  ] }] };
  mount(<IntakeDialog familyId="f1" member={fictionalMember} />);
  const trigger = screen.getByRole("button", { name: /Start health-history intake/ });
  expect(trigger.getAttribute("aria-haspopup")).toBe("dialog");
  expect(trigger.getAttribute("aria-expanded")).toBe("false");
  trigger.focus();
  fireEvent.click(trigger);
  expect(trigger.getAttribute("aria-expanded")).toBe("true");
  fireEvent.change(await screen.findByLabelText("Sex at birth"), { target: { value: "female" } });
  fireEvent.click(screen.getByRole("button", { name: "Review" }));
  fireEvent.click(screen.getByRole("button", { name: "Finish & save" }));
  await screen.findByRole("alert");
  fireEvent.click(screen.getByRole("button", { name: "Close" }));
  fireEvent.click(await screen.findByRole("button", { name: "Leave form" }));
  await waitFor(() => expect(document.activeElement).toBe(trigger));
  fireEvent.click(screen.getByRole("button", { name: /Start health-history intake/ }));
  expect(screen.getByRole("button", { name: "Finish & save" }).closest("fieldset")?.disabled).toBe(true);
  fireEvent.click(screen.getByRole("button", { name: "Retry" }));
  await waitFor(() => expect(wire).toHaveLength(2));
  expect(wire[1]).toEqual(wire[0]); expect(saved.size).toBe(1);
  expect(JSON.parse(wire[0].body)).toMatchObject({ answers: { demographics: { sex: "female" } } });
});
