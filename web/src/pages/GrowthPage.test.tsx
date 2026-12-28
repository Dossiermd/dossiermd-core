import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { demoMembers, withApp } from "../../.storybook/withApp";
import { api } from "@/lib/api";
import type { Measurement } from "@/lib/types";
import { ActiveMemberProvider } from "@/providers/ActiveMemberProvider";
import { GrowthPage } from "./GrowthPage";

const adult = { ...demoMembers[0], id: "mem_self", birth_date: "1980-01-01", is_deceased: false };

/** What the server delivers for `readings`, on an adult's Growth page. */
function mount(readings: Partial<Measurement>[], person = adult) {
  const list = vi.spyOn(api, "listMeasurements").mockImplementation(async (_family, params) =>
    readings.filter((r) => r.metric_type === params?.metric_type) as Measurement[]);
  const App = withApp((qc) => qc.setQueryData(["members", "fam_demo"], [person]), {
    route: "/growth/mem_self",
    routePath: "/growth/:memberId",
  });
  const Page = () => <ActiveMemberProvider><GrowthPage /></ActiveMemberProvider>;
  // The decorator uses hooks, so it renders as a component.
  const Mounted = () => App(Page as never, {} as never) as React.ReactElement;
  render(<Mounted />);
  return list;
}

afterEach(() => { cleanup(); vi.restoreAllMocks(); });

const weight = (over: Partial<Measurement>): Partial<Measurement> => ({
  id: "a", metric_type: "weight", value: 80, unit: "kg",
  canonical_value: 80, canonical_unit: "kg", canonical_status: "ready", canonical_version: 1, ...over,
});

it("reads every growth reading of the whole history, one metric at a time", async () => {
  const list = mount([]);
  await waitFor(() => expect(list).toHaveBeenCalledTimes(4));
  expect(list.mock.calls.map(([, params]) => params?.metric_type)).toEqual(["weight", "height", "head_circumference", "bmi"]);
  for (const [, params] of list.mock.calls) {
    expect(params?.start).toBe("1900-01-01"); // the server otherwise answers the last 90 days
    expect(params?.max_points).toBeUndefined();
  }
});

it.each([
  ["has readings only from later years", weight({ measured_at: "2026-05-01T09:00:00Z" })],
  ["has only a reading that no chart covers", weight({ measured_at: "1998-01-01T09:00:00Z" })],
])("explains the page to an adult who %s", async (_what, reading) => {
  mount([reading]);
  expect(await screen.findByText(/Growth curves stop at age 20/)).toBeTruthy();
});

it("explains the page for someone who died on an unknown day", async () => {
  mount([], { ...adult, is_deceased: true });
  expect(await screen.findByText(/Growth curves stop at age 20/)).toBeTruthy();
});

it("plots BMI from childhood weights and heights when a scale logged one in adulthood", async () => {
  const at = { measured_at: "1990-06-01T09:00:00Z" };
  mount([
    weight({ ...at, value: 32, canonical_value: 32 }),
    weight({ ...at, metric_type: "height", value: 138, unit: "cm", canonical_value: 138, canonical_unit: "cm" }),
    weight({ measured_at: "2026-05-01T09:00:00Z", metric_type: "bmi", value: 24, unit: "kg/m²", canonical_value: 24, canonical_unit: "kg/m²" }),
  ]);
  expect(await screen.findByText(/16\.8 kg\/m²/)).toBeTruthy();
});

it("keeps the charts when a childhood reading needs its unit reviewed", async () => {
  mount([weight({ measured_at: "1982-01-01T09:00:00Z", canonical_status: "needs_review" as never })]);
  expect(await screen.findByText(/1 excluded from calculations/)).toBeTruthy();
  expect(screen.queryByText(/Growth curves stop at age 20/)).toBeNull();
});
