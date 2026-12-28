import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { demoMembers, withApp } from "../../.storybook/withApp";
import { api } from "@/lib/api";
import type { Measurement } from "@/lib/types";
import { ActiveMemberProvider } from "@/providers/ActiveMemberProvider";
import { GrowthPage } from "./GrowthPage";

const adult = { ...demoMembers[0], id: "mem_self", birth_date: "1980-01-01", is_deceased: false };

/** What the server delivers for `readings`, on an adult's Growth page. */
function mount(readings: Partial<Measurement>[]) {
  const list = vi.spyOn(api, "listMeasurements").mockResolvedValue(readings as Measurement[]);
  const App = withApp((qc) => qc.setQueryData(["members", "fam_demo"], [adult]), {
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

it("reads the whole history, because the server otherwise answers the last 90 days", async () => {
  const list = mount([]);
  await waitFor(() => expect(list).toHaveBeenCalled());
  expect(list.mock.calls[0][1]).toMatchObject({ start: "1900-01-01" });
});

it("explains the page to an adult with no readings from before 20", async () => {
  mount([{ id: "a", metric_type: "weight", value: 80, unit: "kg", measured_at: "2026-05-01T09:00:00Z" }]);
  expect(await screen.findByText(/Growth curves stop at age 20/)).toBeTruthy();
});

it("keeps the charts when a childhood reading needs its unit reviewed", async () => {
  mount([{ id: "a", metric_type: "weight", value: 10, unit: "stone?", measured_at: "1982-01-01T09:00:00Z", canonical_status: "needs_review" as never }]);
  expect(await screen.findByText(/1 excluded from calculations/)).toBeTruthy();
  expect(screen.queryByText(/Growth curves stop at age 20/)).toBeNull();
});
