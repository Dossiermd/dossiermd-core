import type { Meta, StoryObj, Decorator } from "@storybook/react";
import { expect, userEvent, within } from "storybook/test";
import { demoFeatureFlags, withApp, pageParameters, demoMembers, demoRecords } from "../../.storybook/withApp";
import { ActiveMemberProvider } from "@/providers/ActiveMemberProvider";
import { HubsPage } from "./HubsPage";

// HubsPage reads the header-selected person through useActiveMember(), which lives in
// ActiveMemberProvider — NOT part of withApp's context set. Nest that provider INSIDE
// withApp's Auth/Unit/Query providers (it consumes useAuth + useUnit) and feed it the
// members it queries (["members","fam_demo"]). Seed the hub list and template catalog.
const withHubs: Decorator = (Story, ctx) =>
  withApp((qc) => {
    qc.setQueryData(["feature-flags"], { ...demoFeatureFlags, hub_builder: true });
    qc.setQueryData(["members", "fam_demo"], demoMembers);
    qc.setQueryData(["records", "fam_demo", "complete", "all"], demoRecords);
    qc.setQueryData(["hubs", "fam_demo", "templates"], [
      { key: "diabetes", label: "Diabetes", title: "Type 2 diabetes", tiles: [] },
      { key: "migraine", label: "Migraine", title: "Migraine", tiles: [] },
    ]);
    qc.setQueryData(["hubs", "fam_demo", "list", "mem_self"], [
      { id: "r:0a0b0101-0000-4000-8000-000000000101:0", member_id: "mem_self", record_id: "rec_condition", is_virtual: true, customized: false, hidden: false, title: "My diabetes", template_key: "diabetes", tile_count: 6, position: 0 },
      { id: "h2", member_id: "mem_self", record_id: null, is_virtual: false, customized: true, hidden: true, title: "Old hub", template_key: null, tile_count: 2, position: 1 },
    ]);

  })(
    () => (
      <ActiveMemberProvider>
        <Story />
      </ActiveMemberProvider>
    ),
    ctx,
  );

const meta = {
  title: "Pages/Hubs",
  component: HubsPage,
  parameters: pageParameters,
  decorators: [withHubs],
} satisfies Meta<typeof HubsPage>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Default: Story = {};

// The saved template match and hidden-hub disclosure.
export const Interactive: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(await canvas.findByRole("link", { name: /My diabetes/ })).toBeTruthy();
    // the diabetes template is matched by template_key (its hub is titled differently),
    // so only Migraine is offered under More dashboards.
    await expect(canvas.getByText("Migraine")).toBeTruthy();
    await expect(canvas.queryByText("Diabetes")).toBeNull();
    await userEvent.click(canvas.getByRole("button", { name: /Show hidden hubs/ }));
    await expect(canvas.getByText("Old hub")).toBeTruthy();
  },

};
