import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, useLocation } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { api } from "@/lib/api";
import { historyPageOf } from "@/lib/historyPage";
import type { Member } from "@/lib/types";
import { ResolvedFlagFixture } from "@/test/ResolvedFlagFixture";
import { FirstStepsCard } from "./FirstStepsCard";
import { clearPrivateOmitted, notePrivateOmitted } from "@/lib/privateOmitted";

const auth = vi.hoisted(() => ({ goals: [] as string[], refreshUser: vi.fn() }));
vi.mock("@/providers/AuthProvider", async (original) => ({
  ...(await original<typeof import("@/providers/AuthProvider")>()),
  useAuth: () => ({ user: { id: "u1", goals: auth.goals }, refreshUser: auth.refreshUser }),
}));
vi.mock("@/lib/capabilities", () => ({ useUnitCapabilities: () => ({ soloMembers: false }) }));
const open = vi.hoisted(() => vi.fn());
vi.mock("@/components/QuickActions", () => ({ useQuickActions: () => open }));

const reading = (over: object) => ({ id: "r1", metric_type: "weight", value: 70, source: "manual", source_id: null, ...over });
beforeEach(() => {
  auth.goals = [];
  open.mockReset();
  for (const read of ["listMeasurements", "listSupplements", "listDocuments", "listCollections"] as const) {
    vi.spyOn(api, read).mockResolvedValue([] as never);
  }
  vi.spyOn(api, "listLabPanels").mockResolvedValue(historyPageOf([]) as never);
  vi.spyOn(api, "updateProfile").mockResolvedValue({} as never);
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); });

const Where = () => { const at = useLocation(); return <p data-testid="at">{at.pathname + at.search}</p>; };
const show = (members = 1) => render(
  <MemoryRouter><QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    <ResolvedFlagFixture familyId="f1" userId="u1" flags={{ medications: true, labs: true, documents: true }}>
      <FirstStepsCard familyId="f1" selfId="self-1" members={Array.from({ length: members }, (_, i) => ({ id: `m${i}` }) as Member)} />
      <Where />
    </ResolvedFlagFixture>
  </QueryClientProvider></MemoryRouter>,
);
const step = (name: RegExp) => screen.findByRole("button", { name });

it("lists the steps for the picked goals, and each opens the app's own form", async () => {
  auth.goals = ["condition", "family", "everyday"];
  show();
  expect(await screen.findByText("0 of 5 done")).toBeTruthy();
  fireEvent.click(await step(/^Add a medicine/)); fireEvent.click(await step(/^Add a family member/)); fireEvent.click(await step(/^Log a reading/));
  expect(open.mock.calls).toEqual([["medication"], ["person"], ["measurement"]]);
  fireEvent.click(await step(/^Add a lab result/));
  expect(screen.getByTestId("at").textContent).toBe("/labs/self-1?do=add-lab");
  fireEvent.click(await step(/^Connect a device/));
  expect(screen.getByTestId("at").textContent).toBe("/integrations");
});

it("drops what the account already holds, and a typed reading is not a connected device", async () => {
  auth.goals = ["family", "everyday"];
  vi.mocked(api.listMeasurements).mockResolvedValue([reading({ source_id: "x" })] as never);
  show(2);
  expect(await screen.findByText("2 of 4 done")).toBeTruthy();
  expect(screen.queryByText("Log a reading")).toBeNull();
  expect(screen.getByText("Connect a device")).toBeTruthy();
});

it("counts a private entry this device can't open", async () => {
  auth.goals = ["condition"];
  notePrivateOmitted("/families/f1/lab-panels?limit=1", true);
  show();
  await step(/^Add a medicine/);
  expect(screen.queryByText("Add a lab result")).toBeNull();
  clearPrivateOmitted();
});

it("counts a reading that came from a device", async () => {
  auth.goals = ["everyday"];
  vi.mocked(api.listMeasurements).mockResolvedValue([reading({ source: "health_app", source_id: "withings" })] as never);
  show();
  expect(await screen.findByText("2 of 4 done")).toBeTruthy();
});

it("goes with the last step", async () => {
  vi.mocked(api.listMeasurements).mockResolvedValue([reading({})] as never);
  for (const read of ["listSupplements", "listDocuments"] as const) vi.mocked(api[read]).mockResolvedValue([{ id: "x" }] as never);
  vi.mocked(api.listLabPanels).mockResolvedValue(historyPageOf([{ id: "x" }]) as never);
  show();
  await act(async () => { await new Promise((resolve) => setTimeout(resolve, 50)); });
  expect(screen.queryByText("Good first steps")).toBeNull();
});

it("shows nothing while a read has failed", async () => {
  vi.mocked(api.listLabPanels).mockRejectedValue(new Error("offline"));
  show();
  await act(async () => { await new Promise((resolve) => setTimeout(resolve, 50)); });
  expect(screen.queryByText("Good first steps")).toBeNull();
});

it("stays hidden once hidden", async () => {
  show();
  fireEvent.click(await step(/^Hide this list/));
  await waitFor(() => expect(api.updateProfile).toHaveBeenCalledWith({ onboarding: { first_steps: "skipped" } }));
  await waitFor(() => expect(auth.refreshUser).toHaveBeenCalled());
});
