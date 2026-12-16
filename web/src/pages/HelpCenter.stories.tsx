import type { Decorator, Meta, StoryObj } from "@storybook/react";
import { expect, userEvent, within } from "storybook/test";
import { withApp, pageParameters } from "../../.storybook/withApp";
import { ThemeProvider } from "@/providers/ThemeProvider";
import { HelpCenter } from "./HelpCenter";

// HelpCenter is ONE component with two chromes: logged-in it renders INSIDE the AppShell
// (which pulls in the whole nav/header + requires ThemeProvider AND ActiveMemberProvider),
// logged-out it renders the standalone, crawlable layout (both /help and /help/:slug are
// PUBLIC routes). We story the public chrome (`user: null`) — the smaller, self-contained
// surface — which renders the identical static help content (registry-backed categories +
// articles) with no queries and no seed. The only extra context it needs is a real
// ThemeProvider for the header's ThemeToggle (useTheme); withApp supplies router/auth/unit.
// useParams() returns no slug at "/help", so the landing (not an article) renders.
const withTheme: Decorator = (Story) => (
  <ThemeProvider>
    <Story />
  </ThemeProvider>
);

const meta = {
  title: "Pages/Help",
  component: HelpCenter,
  parameters: pageParameters,
  decorators: [withTheme, withApp(undefined, { user: null, route: "/help" })],
} satisfies Meta<typeof HelpCenter>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Default: Story = {};

// Multi-step safe interaction: type into the help search box (a read-only, in-memory
// registry search — no network) and assert the topic landing is replaced by the filtered
// results surface, including the specific matching article. Search content renders inline
// in the page (not a portal), so we query within `canvasElement`.
export const Interactive: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const search = await canvas.findByRole("searchbox", { name: /search help articles/i });
    await userEvent.type(search, "recovery");
    // The results header replaces the "Popular articles"/topic landing…
    await expect(await canvas.findByText(/results for/i)).toBeInTheDocument();
    // …and the recovery-phrase article surfaces as a hit.
    await expect(await canvas.findByText("Save your recovery phrase")).toBeInTheDocument();
  },
};
