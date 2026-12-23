import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactElement, ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi, type Mock } from "vitest";
import { NetworkError } from "@/lib/api";
import { ResolvedFlagFixture } from "@/test/ResolvedFlagFixture";
import { AssessmentsPage } from "./AssessmentsPage";
import { NutritionPage } from "./NutritionPage";

// Idempotency keys on the one-tap measurement creates: the daily mood check-in and the water log.
// A check-in whose response is lost leaves the day's readings stale (no row yet), so the retry
// takes the CREATE branch again — without a key that is a second mood row for the day. A lost
// water log retried unkeyed is a second glass the user never drank. With the key, the server
// replays the first write (`app/services/idempotency.py`, `measurement` is a queue kind).

const api = vi.hoisted(() => ({ createMeasurement: vi.fn() }));
const person = { id: "m1", display_name: "Robert", user_id: "u1", is_self: true };

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn(), message: vi.fn() } }));
vi.mock("@/lib/memberRoute", () => ({ useMemberRoute: () => ({ activeMember: "m1" }) }));
vi.mock("@/lib/onboarding", () => ({ useShouldShowSetup: () => false }));
vi.mock("@/components/WriteGate", () => ({
  WriteGate: ({ children }: { children: ReactNode }) => <>{children}</>,
}));
// Dialogs and cards this test never opens: out of the render so their own queries stay quiet.
vi.mock("@/components/TakeAssessmentDialog", () => ({ TakeAssessmentDialog: () => null }));
vi.mock("@/components/AssessmentReminderDialog", () => ({ AssessmentReminderDialog: () => null }));
vi.mock("@/components/AddFoodDialog", () => ({ AddFoodDialog: () => null }));
vi.mock("@/components/NutritionGoalDialog", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/components/NutritionGoalDialog")>()),
  NutritionGoalDialog: () => null,
}));
vi.mock("@/components/PageSetup", () => ({ PageSetup: () => null }));
vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api")>();
  return {
    ...actual,
    api: {
      ...actual.api,
      ...api,
      listMembers: vi.fn(async () => [person]),
      listMeasurements: vi.fn(async () => []),
      getQuestionnaireCatalog: vi.fn(async () => ({ questionnaires: [], crisis_resources: [] })),
      listAssessments: vi.fn(async () => []),
      unitUsage: vi.fn(async () => ({ nutrition_units: "metric" })),
      listFoodEntries: vi.fn(async () => ({ items: [], nextCursor: null })),
      getNutritionGoal: vi.fn(async () => null),
    },
  };
});

function renderPage(ui: ReactElement) {
  const client = new QueryClient({
    defaultOptions: { mutations: { retry: false }, queries: { retry: false } },
  });
  // The real providers, with the policy already resolved.
  render(
    <QueryClientProvider client={client}>
      <ResolvedFlagFixture familyId="f1" userId="u1" flags={{ measurements: true, nutrition: true, assessments: true }}>
        <MemoryRouter>{ui}</MemoryRouter>
      </ResolvedFlagFixture>
    </QueryClientProvider>,
  );
}

const keysOf = (fn: Mock) =>
  fn.mock.calls.map((c) => (c[c.length - 1] as { idempotencyKey?: string } | undefined)?.idempotencyKey);
const calledTimes = (fn: Mock, n: number) => waitFor(() => expect(fn).toHaveBeenCalledTimes(n));

/** Tap, wait for the call and for the button to re-enable (the mutation has settled). */
async function tap(name: string, n: number) {
  const button = await screen.findByRole("button", { name });
  await waitFor(() => expect((button as HTMLButtonElement).disabled).toBe(false));
  fireEvent.click(button);
  await calledTimes(api.createMeasurement, n);
  await waitFor(() =>
    expect((screen.getByRole("button", { name }) as HTMLButtonElement).disabled).toBe(false),
  );
}

/** Tap and wait for the call only: after a lost response the control stays held for Retry. */
async function press(name: string, n: number) {
  const button = await screen.findByRole("button", { name });
  await waitFor(() => expect((button as HTMLButtonElement).disabled).toBe(false));
  fireEvent.click(button);
  await calledTimes(api.createMeasurement, n);
}

/** After an UNCONFIRMED save the same details are re-sent, under the same key, by "Retry". */
async function retry(n: number) {
  fireEvent.click(await screen.findByRole("button", { name: "Retry" }));
  await calledTimes(api.createMeasurement, n);
  await waitFor(() => expect(screen.queryByRole("button", { name: "Retry" })).toBeNull());
}

beforeEach(() => {
  api.createMeasurement.mockReset();
});

describe("AssessmentsPage mood check-in", () => {
  it("anAssessmentCheckInRetryReusesTheKey", async () => {
    api.createMeasurement.mockRejectedValueOnce(new NetworkError()).mockResolvedValue({ id: "r1" });
    renderPage(<AssessmentsPage />);

    await press("Mood 5 of 10", 1);
    await retry(2);
    const keys = keysOf(api.createMeasurement);
    expect(keys[0]).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
    expect(keys[1]).toBe(keys[0]);
    // Another scale is another row for the day: its own key.
    await tap("Stress 5 of 10", 3);
    expect(keysOf(api.createMeasurement)[2]).not.toBe(keys[0]);
  });
});

describe("NutritionPage water log", () => {
  it("aWaterLogRetryReusesTheKey", async () => {
    api.createMeasurement.mockRejectedValueOnce(new NetworkError()).mockResolvedValue({ id: "w1" });
    renderPage(<NutritionPage />);

    await press("+200 ml", 1);
    await retry(2);
    const keys = keysOf(api.createMeasurement);
    expect(keys[0]).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
    expect(keys[1]).toBe(keys[0]);
  });

  it("aSecondGlassAfterSuccessGetsANewKey", async () => {
    api.createMeasurement.mockResolvedValue({ id: "w1" });
    renderPage(<NutritionPage />);

    await tap("+200 ml", 1);
    await tap("+200 ml", 2);
    const keys = keysOf(api.createMeasurement);
    expect(keys[0]).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
    expect(keys[1]).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
    expect(keys[1]).not.toBe(keys[0]);
  });
});
