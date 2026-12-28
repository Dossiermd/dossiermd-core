import type { QueryClient } from "@tanstack/react-query";
import type { Meta, StoryObj } from "@storybook/react";
import { expect, userEvent, within } from "storybook/test";
import {
  demoEvents,
  demoMe,
  demoMembers,
  demoSupplements,
  pageParameters,
  withApp,
} from "../../.storybook/withApp";
import type { CalendarEvent } from "@/lib/types";
import { signalDailyKey, signalDailyWindow, signalSummaryWindows } from "@/lib/useSignals";
import { addDaysIso, effectiveTimeZone, today } from "@/lib/utils";
import { QuickActionsProvider } from "@/components/QuickActions";
import { ActiveMemberProvider } from "@/providers/ActiveMemberProvider";
import { HomePage } from "./HomePage";

// Home reads the active unit + signed-in user from context and resolves "me" from the members
// list. The sweep (lib/useSignals.ts) reads its OWN query keys, and a read that fails is reported
// as a failure rather than folded into "all clear" — so stories seed every sweep key, and
// anything left unseeded rejects in the network-less harness (`documents: false` relies on it).
function seedSweep(
  qc: QueryClient,
  { documents = true, events = [] as CalendarEvent[], supplements = [] as typeof demoSupplements } = {},
) {
  qc.setQueryData(["events", "fam_demo", "signals"], events);
  qc.setQueryData(signalDailyKey("fam_demo", signalDailyWindow(today())), { days: [], coverage: { complete: true, rebuilding: false } });
  // Measurement findings come from the complete server summaries (current and previous window).
  const windows = signalSummaryWindows(today(), effectiveTimeZone());
  for (const [which, w] of [["current", windows.current], ["previous", windows.previous]] as const) {
    qc.setQueryData(["measurements", "fam_demo", "signals-summary", which, w.start, w.end, w.tz, 1, 1, 12, 0], []);
  }
  qc.setQueryData(["metric-ranges", "fam_demo"], []);
  qc.setQueryData(["supplements", "fam_demo", "signals"], supplements);
  qc.setQueryData(["lab-panels", "fam_demo", "signals"], []);
  if (documents) qc.setQueryData(["documents", "fam_demo", "signals"], []);
}

function seedMine(qc: QueryClient) {
  qc.setQueryData(["records", "fam_demo", "complete", "mem_self"], { rows: [], privateLeftOut: false });
  qc.setQueryData(["audit", "fam_demo", 6], []);
  qc.setQueryData(["measurements", "fam_demo", "mem_self"], { complete: true, readings: [] });
  qc.setQueryData(["metric-ranges", "fam_demo", "mem_self"], []);
}

const overdue = (id: string, memberId: string, title: string, daysAgo: number): CalendarEvent => ({
  ...demoEvents[0],
  id,
  member_id: memberId,
  title,
  scheduled_for: addDaysIso(today(), -daysAgo),
});

const meta = {
  title: "Pages/Home",
  component: HomePage,
  parameters: pageParameters,
} satisfies Meta<typeof HomePage>;

export default meta;
type Story = StoryObj<typeof meta>;

// An account with nothing logged: the sweep checked nothing, so the page must SAY so — never
// "Nothing needs you", which is a claim about data that isn't there.
export const Default: Story = {
  decorators: [
    withApp((qc) => {
      qc.setQueryData(["members", "fam_demo"], demoMembers);
      seedSweep(qc);
      seedMine(qc);
    }),
  ],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect((await canvas.findAllByText("Not enough logged to check yet."))[0]).toBeVisible();
    await expect(canvas.queryByText(/Nothing needs you/i)).toBeNull();
  },
};

// A family with something on the line: overdue items, appointments ahead and today's doses.
// Every link that opens someone's records carries the signed-in person's id — bare member routes
// inherit the last globally-selected relative.
export const Family: Story = {
  decorators: [
    withApp((qc) => {
      qc.setQueryData(["members", "fam_demo"], demoMembers);
      seedSweep(qc, {
        events: [
          overdue("evt_inr", "mem_partner", "INR test", 2),
          overdue("evt_bloods", "mem_child", "Blood test", 6),
          ...demoEvents,
        ],
        supplements: demoSupplements,
      });
      seedMine(qc);
    }),
  ],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(await canvas.findByRole("heading", { name: "Everyone, over time" })).toBeVisible();
    await expect(canvas.getByText("Two things need you, both new this week. Nothing is urgent.")).toBeVisible();
    await expect(canvas.getByRole("link", { name: "Log a reading" })).toHaveAttribute(
      "href",
      "/measurements/mem_self",
    );
    await expect(canvas.getByRole("link", { name: "All measurements" })).toHaveAttribute(
      "href",
      "/measurements/mem_self",
    );
    await expect(canvas.getByRole("link", { name: "Regimen" })).toHaveAttribute(
      "href",
      "/supplements/mem_self",
    );
    await expect(canvas.getByRole("link", { name: "Your profile" })).toHaveAttribute(
      "href",
      "/people/mem_self",
    );

    // Picking a marker on the line rings its card in What needs you.
    const marker = canvas.getByRole("button", { name: /INR test was due 2 days ago/ });
    await userEvent.click(marker);
    await expect(marker).toHaveAttribute("aria-pressed", "true");
  },
};

// Every sweep read fails (nothing seeded but the people list). An outage must read as
// "couldn't check", never as the all-clear it used to become.
export const BriefingUnavailable: Story = {
  decorators: [
    withApp((qc) => {
      qc.setQueryData(["members", "fam_demo"], demoMembers);
      seedMine(qc);
    }),
  ],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(await canvas.findByText(/Couldn['’]t check everything/)).toBeVisible();
    await expect(canvas.queryByText(/Nothing needs you/i)).toBeNull();
    await expect(canvas.queryByText(/Not enough logged/i)).toBeNull();
    // The regimen read failed too: that is "couldn't load", never "nothing to take". Each read
    // reports its own failure as it lands, so wait for this one rather than assume it landed
    // with the first.
    await expect(await canvas.findByText(/Couldn['’]t load your doses/)).toBeVisible();
  },
};

// A partial sweep: appointments loaded, documents failed. The page shows what loaded and never
// says "Nothing is urgent", which is a claim about everything.
export const SignalsIncomplete: Story = {
  decorators: [
    withApp((qc) => {
      qc.setQueryData(["members", "fam_demo"], demoMembers);
      seedSweep(qc, { documents: false, events: demoEvents });
      seedMine(qc);
    }),
  ],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect((await canvas.findAllByText("Cardiology check-up"))[0]).toBeVisible();
    await expect(await canvas.findByText(/Couldn['’]t check everything/)).toBeVisible();
    await expect(canvas.queryByText(/Nothing is urgent/i)).toBeNull();
  },
};

// Just set up: the first steps sit under the dark band.
export const FirstSteps: Story = {
  decorators: [
    (Story) => <ActiveMemberProvider><QuickActionsProvider><Story /></QuickActionsProvider></ActiveMemberProvider>,
    withApp(
      (qc) => {
        qc.setQueryData(["members", "fam_demo"], [demoMembers[0]]);
        seedSweep(qc);
        seedMine(qc);
        qc.setQueryData(["supplements", "fam_demo", "setup-probe"], []);
        qc.setQueryData(["lab-panels", "fam_demo", "setup-probe"], { items: [], nextCursor: null });
        qc.setQueryData(["measurements", "fam_demo", "first-steps"], []);
        qc.setQueryData(["documents", "fam_demo", { ungrouped: true }], []);
        qc.setQueryData(["collections", "fam_demo"], []);
      },
      { user: { ...demoMe, goals: ["condition"], onboarding: { welcome: "done", first_steps: "done" } } },
    ),
  ],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(await canvas.findByRole("heading", { name: "Good first steps" })).toBeVisible();
    await expect(canvas.getByRole("button", { name: /^Add a medicine/ })).toBeVisible();
  },
};
