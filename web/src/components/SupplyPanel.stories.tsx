import type { Meta, StoryObj } from "@storybook/react";
import { expect, userEvent, within } from "storybook/test";
import { demoSupplements, withApp } from "../../.storybook/withApp";
import { SupplyPanel } from "@/components/SupplyPanel";
import type { Schemas } from "@/lib/schema";
import { SUPPLY_COPY } from "@/lib/supply";
import type { Supplement } from "@/lib/types";
import { addDaysIso, today } from "@/lib/utils";

// The stack card's supply block: the server's
// status worded by lib/supply.ts, Refilled / Count… for writers, and the supply history.

const SUPPLY: Schemas["SupplyOut"] = {
  unit: "tablet", per_dose: 1, pack_size: 30, warn_days: 7, warn_left: 5, on_hand: 23, status: "ok",
  as_needed: false, runs_out_on: addDaysIso(today(), 23), enough_until: addDaysIso(today(), 22), days_left: 23,
  beyond_horizon: false, counted_at: `${addDaysIso(today(), -14)}T09:00:00Z`,
  last_refill_at: `${addDaysIso(today(), -3)}T18:30:00Z`, as_of: today(),
};
const item = (id: string, name: string, supply: Partial<Schemas["SupplyOut"]>): Supplement => ({
  ...demoSupplements[0], id, name, kind: "medication", supply: { ...SUPPLY, ...supply },
});
const OK = item("supply_ok", "Metformin", {});
const LOW = item("supply_low", "Lisinopril", { status: "low", on_hand: 4, days_left: 4, last_refill_at: null });
const OUT = item("supply_out", "Sertraline", { status: "out", on_hand: 0, days_left: 0, enough_until: null });
const UNKNOWN = item("supply_unknown", "Inhaler", { status: "needs_count", on_hand: null, unit: "puff", as_needed: true, days_left: null, enough_until: null, counted_at: null, last_refill_at: null });

const HISTORY: Schemas["StockEventOut"][] = [
  { id: "e3", kind: "refill", quantity: 30, unit: "tablet", recorded_at: SUPPLY.last_refill_at!, removable: true },
  { id: "e2", kind: "count", quantity: 12, unit: "tablet", recorded_at: SUPPLY.counted_at!, removable: true },
  { id: "e1", kind: "dose_size", quantity: 1, unit: "tablet", recorded_at: SUPPLY.counted_at!, removable: false },
];

const meta = {
  title: "Components/SupplyPanel",
  component: SupplyPanel,
  args: { familyId: "fam_demo", memberId: "mem_self", supplement: OK },
  decorators: [
    withApp((qc) => {
      qc.setQueryData(["supplements", "fam_demo", "mem_self", "supply-stock", OK.id], HISTORY);
    }),
  ],
} satisfies Meta<typeof SupplyPanel>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Statuses: Story = {
  render: (args) => (
    <div className="grid max-w-md gap-4">
      {[OK, LOW, OUT, UNKNOWN].map((s) => <SupplyPanel key={s.id} {...args} supplement={s} />)}
    </div>
  ),
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(canvas.getByText("Running low · about 4 days left")).toBeInTheDocument();
    await expect(canvas.getByText("Out of supply · refill or update the count")).toBeInTheDocument();
    await expect(canvas.getByText("Supply unknown · count what you have")).toBeInTheDocument();
    await expect(canvas.getAllByRole("button", { name: SUPPLY_COPY.action_refill })).toHaveLength(4);
  },
};

export const History: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(canvas.getByRole("button", { name: SUPPLY_COPY.action_history }));
    const list = await canvas.findByRole("list", { name: SUPPLY_COPY.history_title });
    await expect(within(list).getAllByRole("listitem")).toHaveLength(3);
    // ✕ only on the removable entries, each named for what it removes.
    await expect(within(list).getAllByRole("button")).toHaveLength(2);
    await expect(canvas.getByText(SUPPLY_COPY.history_note)).toBeInTheDocument();
  },
};
