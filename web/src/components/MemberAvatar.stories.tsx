import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { Meta, StoryObj } from "@storybook/react";
import { GeneratedAvatar } from "./GeneratedAvatar";
import { MemberAvatar } from "./MemberAvatar";

// MemberAvatar reads its photo via TanStack Query, so it needs a QueryClientProvider even
// when hasPhoto=false (the query is disabled and it renders the GeneratedAvatar fallback,
// with no network). GeneratedAvatar itself is pure (initials on a name-seeded gradient).
const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });

const meta = {
  title: "Shared/MemberAvatar",
  component: MemberAvatar,
  tags: ["autodocs"],
  decorators: [
    (Story) => (
      <QueryClientProvider client={qc}>
        <Story />
      </QueryClientProvider>
    ),
  ],
  args: {
    familyId: "fam_demo",
    memberId: "mem_demo",
    name: "Jane Doe",
    hasPhoto: false,
    className: "size-16",
  },
} satisfies Meta<typeof MemberAvatar>;

export default meta;
type Story = StoryObj<typeof meta>;

/** No photo → the deterministic generated fallback (accessible SVG, aria-label = name). */
export const GeneratedFallback: Story = {};

/** The same person renders identically everywhere because the gradient + initials are
 * seeded on the normalised name — so distinct people get distinct, stable avatars. */
export const DistinctPeople: Story = {
  render: () => (
    <div className="flex gap-3">
      {["Jane Doe", "John Smith", "Ada Lovelace", "Grace Hopper"].map((name) => (
        <GeneratedAvatar key={name} name={name} className="size-12" />
      ))}
    </div>
  ),
};
