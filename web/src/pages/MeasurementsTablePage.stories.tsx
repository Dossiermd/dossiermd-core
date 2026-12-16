import type { Meta, StoryObj, Decorator } from "@storybook/react";
import { expect, userEvent, within } from "storybook/test";
import { demoMembers, pageParameters, withApp } from "../../.storybook/withApp";
import { ActiveMemberProvider } from "@/providers/ActiveMemberProvider";
import { MeasurementsTablePage } from "./MeasurementsTablePage";

// MeasurementsTablePage is member-scoped via useMemberRoute (mode "query", so no route param —
// the member rides in ?member=), which reads the global selection through useActiveMember; that
// throws unless an ActiveMemberProvider is present (it is NOT part of withApp). The provider
// depends on the Auth/Unit/Query contexts, so it must render INSIDE them: as the innermost
// (first) decorator, with withApp outermost (last). We seed the members list so the active
// person resolves to "mem_self" (populating the header), and seed that person's measurements +
// metric-ranges empty so the now-enabled queries render the empty table state without a network
// call. Measurements is a useInfiniteQuery, so its seeded data must be the InfiniteData shape
// ({pages, pageParams}) — one empty page — not a bare array. All page data access is guarded
// (?. / ?? []), so nothing throws.
const withActiveMember: Decorator = (Story) => (
  <ActiveMemberProvider>
    <Story />
  </ActiveMemberProvider>
);

const meta = {
  title: "Pages/Measurements Table",
  component: MeasurementsTablePage,
  parameters: pageParameters,
  decorators: [
    withActiveMember,
    withApp((qc) => {
      qc.setQueryData(["members", "fam_demo"], demoMembers);
      qc.setQueryData(["measurements", "fam_demo", "mem_self", "raw"], {
        pages: [[]],
        pageParams: [0],
      });
      qc.setQueryData(["metric-ranges", "fam_demo", "mem_self"], []);
    }),
  ],
} satisfies Meta<typeof MeasurementsTablePage>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Default: Story = {};

// Multi-step, network-free interaction: the header's "Log measurement" button opens the shared
// AddMeasurementDialog (a Radix dialog rendered in a portal on document.body). We click it and
// assert the dialog surfaced — no form is submitted, so nothing hits the dead api.
export const Interactive: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(await canvas.findByRole("link", { name: /back to measurements/i })).toHaveAttribute(
      "href",
      "/measurements/mem_self",
    );
    await userEvent.click(await canvas.findByRole("button", { name: /log measurement/i }));
    const body = within(document.body);
    const dialog = await body.findByRole("dialog");
    await expect(dialog).toBeInTheDocument();
    await expect(await body.findByText(/record a measurement/i)).toBeInTheDocument();
  },
};
