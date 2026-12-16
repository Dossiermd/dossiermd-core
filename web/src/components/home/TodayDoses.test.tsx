import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { demoMembers, demoSupplements } from "../../../.storybook/withApp";
import type { Schemas } from "@/lib/schema";
import { SUPPLY_COPY } from "@/lib/supply";
import type { Supplement } from "@/lib/types";
import { TodayDoses } from "./TodayDoses";

// Home's doses card lists what is running low:
// the signed-in person's low and out items, private ones included, in `runningLow` order.

const supply = (status: Schemas["SupplyOut"]["status"], days_left: number | null, on_hand: number): Schemas["SupplyOut"] => ({
  unit: "tablet", per_dose: 1, pack_size: 30, warn_days: 7, warn_left: 5, on_hand, status, as_needed: false,
  runs_out_on: null, enough_until: null, days_left, beyond_horizon: false, counted_at: null, last_refill_at: null,
  as_of: "2026-11-15",
});
const item = (id: string, name: string, s: Schemas["SupplyOut"] | null, patch: Partial<Supplement> = {}): Supplement => ({
  ...demoSupplements[0], id, name, member_id: "mem_self", kind: "medication", supply: s, ...patch,
});

beforeEach(() => {
  vi.spyOn(globalThis, "fetch").mockImplementation(() => new Promise(() => {}));
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); });

const mount = (items: Supplement[]) => render(
  <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    <MemoryRouter>
      <TodayDoses familyId="fam_demo" member={demoMembers[0]} members={demoMembers} items={items}
        canEdit={false} failed={false} onRetry={() => {}} />
    </MemoryRouter>
  </QueryClientProvider>,
);

it("lists low and out items in runningLow order, each linking to its item", () => {
  mount([
    item("a", "Vitamin D", supply("ok", 30, 60), { kind: "supplement" }),
    item("b", "Lisinopril", supply("low", 5, 5)),
    item("c", "Metformin", supply("out", 0, 0)),
    item("d", "Sertraline", supply("low", 2, 2), { exclude_from_processing: true }),
  ]);
  const block = screen.getByRole("list", { name: SUPPLY_COPY.running_low_heading });
  const links = within(block).getAllByRole("link");
  expect(links.map((l) => l.textContent)).toEqual([
    "Metformin · Out of supply · refill or update the count",
    "Sertraline · Running low · about 2 days left",
    "Lisinopril · Running low · about 5 days left",
  ]);
  expect(links[0].getAttribute("href")).toBe("/medications/mem_self?item=c");
});

it("shows no Running low block when nothing is low", () => {
  mount([item("a", "Vitamin D", supply("ok", 30, 60)), item("b", "Iron", null)]);
  expect(screen.queryByText(SUPPLY_COPY.running_low_heading)).toBeNull();
});
