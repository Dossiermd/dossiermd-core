import { FeatureFlagProvider } from "@/lib/featureFlags";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactElement, ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi, type Mock } from "vitest";
import { ApiError, NetworkError } from "@/lib/api";
import { CyclePage } from "./CyclePage";
import { InsurancePage } from "./InsurancePage";
import { SleepPage } from "./SleepPage";
import { SchedulePage } from "./SchedulePage";
import { ImmunizationsPage } from "./ImmunizationsPage";
import { today } from "@/lib/utils";

// Idempotency keys on the page-level reminder creates. Each one is a RECURRING
// calendar event, so a Save pressed again after a lost response (timeout, dropped connection,
// proxy 502 after the commit) used to leave two reminders that each nudge forever. With the
// same Idempotency-Key the server replays the first create instead. The key must not outlive
// what it was minted for either: after a save, the next reminder is a new create, never a
// replay of the first one's receipt.

const api = vi.hoisted(() => ({ createEvent: vi.fn(), resolveEvent: vi.fn(), listEvents: vi.fn() }));
const route = vi.hoisted(() => ({ activeMember: "m1" }));
const person = { id: "m1", display_name: "Robert", user_id: "u1", is_self: true };
const sibling = { id: "m2", display_name: "Rosa", user_id: null, is_self: false };
const policies = [
  { id: "p1", insurer: "Acme", member_id: "m1", renewal_date: "2099-03-01" },
  { id: "p2", insurer: "Globex", member_id: "m1", renewal_date: "2099-06-01" },
];

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/providers/AuthProvider", async (importOriginal) => ({
  ...await importOriginal<typeof import("@/providers/AuthProvider")>(),
  useAuth: () => ({ user: { id: "u1", onboarding: { immunizations: "done" } } }),
}));
vi.mock("@/providers/UnitProvider", () => ({
  useUnit: () => ({ activeUnit: { id: "f1", role: "owner" } }),
}));
vi.mock("@/lib/memberRoute", () => ({
  useMemberRoute: () => ({ activeMember: route.activeMember }),
}));
vi.mock("@/components/WriteGate", () => ({
  WriteGate: ({ children }: { children: ReactNode }) => <>{children}</>,
}));
vi.mock("@/lib/api", async (importOriginal) => {
  // Everything the module exports stays real (events, error classes, epochs); only `api` is stubbed.
  const actual = await importOriginal<typeof import("@/lib/api")>();
  const known: Record<string, unknown> = {
    ...api,
    listMembers: vi.fn(async () => [person, sibling]),
    // One logged period, so the Cycle page shows its reminder card (it hides without data).
    listCycle: vi.fn(async () => [
      { id: "c1", member_id: "m1", logged_on: "2026-09-01", flow: "medium", symptoms: [] },
    ]),
    getCyclePreference: vi.fn(async () => ({})),
    unitUsage: vi.fn(async () => ({ default_private: false })),
    listInsurancePolicies: vi.fn(async () => ({ items: policies, nextCursor: null })),
  };
  // Every other read the pages make answers an empty list.
  const fallback = new Map<string, Mock>();
  return {
    ...actual,
    sessionEpoch: () => 0,
    api: new Proxy(known, {
      get: (target, name: string) => {
        if (name in target) return target[name];
        if (!fallback.has(name)) fallback.set(name, vi.fn(async () => []));
        return fallback.get(name);
      },
    }),
  };
});

function renderPage(ui: ReactElement) {
  const client = new QueryClient({
    defaultOptions: { mutations: { retry: false }, queries: { retry: false } },
  });
  client.setQueryData(["feature-flags", "u1", 0, "f1"], {cycle: true, sleep: true});
  const wrap = (el: ReactElement) => (
    <QueryClientProvider client={client}>
      <FeatureFlagProvider><MemoryRouter>{el}</MemoryRouter></FeatureFlagProvider>
    </QueryClientProvider>
  );
  const result = render(wrap(ui));
  // A NEW element each time, so the page sees the route switch.
  return { rerender: (next: ReactElement) => result.rerender(wrap(next)) };
}

const keysOf = (fn: Mock) =>
  fn.mock.calls.map((c) => (c[c.length - 1] as { idempotencyKey?: string } | undefined)?.idempotencyKey);
const calledTimes = (fn: Mock, n: number) => waitFor(() => expect(fn).toHaveBeenCalledTimes(n));
/** The button re-enables once the mutation settles; a click while pending is swallowed. */
const clickWhenEnabled = async (name: RegExp) => {
  const button = screen.queryByRole("button", { name: "Retry" }) ?? await screen.findByRole("button", { name });
  await waitFor(() => expect((button as HTMLButtonElement).disabled).toBe(false));
  fireEvent.click(button);
};

function expectSameKey(fn: Mock) {
  const [first, retry] = keysOf(fn);
  expect(first).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
  expect(retry).toBe(first);
}

function expectDifferentKeys(fn: Mock) {
  const keys = keysOf(fn);
  expect(keys).toHaveLength(2);
  expect(keys[0]).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
  expect(keys[1]).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
  expect(keys[1]).not.toBe(keys[0]);
}

beforeEach(() => {
  api.createEvent.mockReset();
  api.resolveEvent.mockReset();
  api.listEvents.mockReset().mockResolvedValue([]);
  window.dispatchEvent(new Event("dossiermd:local-phi-cleared"));
  route.activeMember = "m1";
});

describe("SleepPage reminder", () => {
  const setReminder = () => clickWhenEnabled(/^Set reminder$/);

  it("retryReusesTheKey", async () => {
    api.createEvent.mockRejectedValueOnce(new NetworkError("offline")).mockResolvedValue({ id: "e1" });
    renderPage(<SleepPage />);
    await setReminder();
    await calledTimes(api.createEvent, 1);
    await setReminder();
    await calledTimes(api.createEvent, 2);
    expectSameKey(api.createEvent);
  });

  it("aNewReminderAfterSuccessGetsANewKey", async () => {
    api.createEvent.mockResolvedValue({ id: "e1" });
    renderPage(<SleepPage />);
    await setReminder();
    await calledTimes(api.createEvent, 1);
    await setReminder();
    await calledTimes(api.createEvent, 2);
    expectDifferentKeys(api.createEvent);
  });

  it("anotherPersonsReminderGetsANewKey", async () => {
    // The card stays mounted across a person switch: a key held after an unanswered attempt for
    // Robert must not answer Rosa's reminder with Robert's receipt.
    api.createEvent.mockRejectedValueOnce(new NetworkError("offline")).mockResolvedValue({ id: "e2" });
    const { rerender } = renderPage(<SleepPage />);
    await setReminder();
    await calledTimes(api.createEvent, 1);
    route.activeMember = "m2";
    rerender(<SleepPage />);
    await setReminder();
    await calledTimes(api.createEvent, 2);
    expect(api.createEvent.mock.calls[1][1]).toMatchObject({ member_id: "m2" });
    expectDifferentKeys(api.createEvent);
  });
});

describe("CyclePage reminder", () => {
  const remindDaily = () => clickWhenEnabled(/^Remind me daily$/);

  it("retryReusesTheKey", async () => {
    api.createEvent.mockRejectedValueOnce(new NetworkError("offline")).mockResolvedValue({ id: "e1" });
    renderPage(<CyclePage />);
    await remindDaily();
    await calledTimes(api.createEvent, 1);
    await remindDaily();
    await calledTimes(api.createEvent, 2);
    expectSameKey(api.createEvent);
  });

  it("aNewReminderAfterSuccessGetsANewKey", async () => {
    api.createEvent.mockResolvedValue({ id: "e1" });
    renderPage(<CyclePage />);
    await remindDaily();
    await calledTimes(api.createEvent, 1);
    await remindDaily();
    await calledTimes(api.createEvent, 2);
    expectDifferentKeys(api.createEvent);
  });
});

describe("InsurancePage renewal reminder", () => {
  const openPolicies = async () => {
    renderPage(<InsurancePage />);
    fireEvent.mouseDown(await screen.findByRole("tab", { name: "Policies" }));
    await screen.findByRole("button", { name: /renewal reminder for Acme/ });
  };
  const remind = (insurer: string) => clickWhenEnabled(new RegExp(`renewal reminder for ${insurer}`));

  it("retryReusesTheKey", async () => {
    api.createEvent.mockRejectedValueOnce(new NetworkError("offline")).mockResolvedValue({ id: "e1" });
    await openPolicies();
    await remind("Acme");
    await calledTimes(api.createEvent, 1);
    await remind("Acme");
    await calledTimes(api.createEvent, 2);
    expectSameKey(api.createEvent);
  });

  it("aNewReminderAfterSuccessGetsANewKey", async () => {
    api.createEvent.mockResolvedValue({ id: "e1" });
    await openPolicies();
    await remind("Acme");
    await calledTimes(api.createEvent, 1);
    await remind("Acme");
    await calledTimes(api.createEvent, 2);
    expectDifferentKeys(api.createEvent);
  });

  it("twoPoliciesGetTwoKeys", async () => {
    // Acme's first tap went unanswered; Globex's reminder is a different create, not its replay.
    api.createEvent.mockRejectedValueOnce(new NetworkError("offline")).mockResolvedValue({ id: "e2" });
    await openPolicies();
    await remind("Acme");
    await calledTimes(api.createEvent, 1);
    fireEvent.click(await screen.findByRole("button", { name: "Add a renewal reminder for Globex" }));
    await calledTimes(api.createEvent, 2);
    expect(api.createEvent.mock.calls[1][1]).toMatchObject({ title: expect.stringContaining("Globex") });
    expectDifferentKeys(api.createEvent);
  });
});


it.each([
  ["Sleep", () => <SleepPage />, /^Set reminder$/],
  ["Cycle", () => <CyclePage />, /^Remind me daily$/],
  ["Policy", () => <InsurancePage />, /renewal reminder for Acme/],
] as const)("%s reminder starts a new attempt only after review and another save", async (name, page, submitName) => {
  api.createEvent.mockRejectedValueOnce(new ApiError(409, "spent", undefined, true)).mockResolvedValue({ id: "new-event" });
  renderPage(page());
  if (name === "Policy") fireEvent.mouseDown(await screen.findByRole("tab", { name: "Policies" }));
  await clickWhenEnabled(submitName);
  await screen.findByRole("alert");
  fireEvent.click(screen.getByRole("button", { name: "Start a new entry" }));
  fireEvent.click(screen.getByRole("button", { name: "Start new entry" }));
  expect(api.createEvent).toHaveBeenCalledTimes(1);
  await clickWhenEnabled(submitName);
  await calledTimes(api.createEvent, 2);
  expectDifferentKeys(api.createEvent);
});


it("starts a reviewed vaccination booking only after another Schedule", async () => {
  api.createEvent.mockRejectedValueOnce(new ApiError(409, "spent", undefined, true)).mockResolvedValue({ id: "new-event" });
  renderPage(<ImmunizationsPage />);
  fireEvent.click((await screen.findAllByRole("button", { name: /^Schedule / }))[0]);
  fireEvent.change(screen.getByLabelText("Date"), { target: { value: "2030-01-15" } });
  fireEvent.click(screen.getByRole("button", { name: "Schedule" }));
  await screen.findByRole("alert");
  fireEvent.click(screen.getByRole("button", { name: "Start a new entry" }));
  fireEvent.click(screen.getByRole("button", { name: "Start new entry" }));
  expect(api.createEvent).toHaveBeenCalledTimes(1);
  expect((screen.getByLabelText("Date") as HTMLInputElement).value).toBe("2030-01-15");
  fireEvent.click(screen.getByRole("button", { name: "Schedule" }));
  await calledTimes(api.createEvent, 2);
  expectDifferentKeys(api.createEvent);
});

it("starts a reviewed calendar row resolve only after another Mark done", async () => {
  const event = { id: "reviewed-row", member_id: "m1", event_type: "appointment", title: "Appointment", scheduled_for: today(),
    status: "scheduled", recurrence_interval: null, recurrence_unit: null };
  api.listEvents.mockResolvedValue([event]);
  api.resolveEvent.mockRejectedValueOnce(new ApiError(409, "spent", undefined, true)).mockResolvedValue(event);
  renderPage(<SchedulePage />);
  fireEvent.click(await screen.findByRole("button", { name: "Mark done" }));
  await screen.findByRole("alert");
  fireEvent.click(screen.getByRole("button", { name: "Start a new entry" }));
  fireEvent.click(screen.getByRole("button", { name: "Start new entry" }));
  expect(api.resolveEvent).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByRole("button", { name: "Mark done" }));
  await calledTimes(api.resolveEvent, 2);
  expectDifferentKeys(api.resolveEvent);
});
