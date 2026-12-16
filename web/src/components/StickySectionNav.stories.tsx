import type { Meta, StoryObj } from "@storybook/react";
import { expect, userEvent, within } from "storybook/test";
import { useState } from "react";
import { StickySectionNav, type SectionNavItem } from "./StickySectionNav";
import { Disclosure } from "./ui/disclosure";
import { SectionCard } from "./ui/section";

// The in-page anchor rail used by long profile pages (PersonPage). It's purely navigational —
// it never changes what the page renders — so the stories mount it above real `<section id=…>`
// blocks and check the two contracts that matter: every chip is a keyboard-reachable link that
// names a section, and `onNavigate` fires so a page can expand a collapsed target before the
// reader lands on it.
const ITEMS: SectionNavItem[] = [
  { id: "records", label: "Records" },
  { id: "allergies", label: "Allergies" },
  { id: "measurements", label: "Measurements" },
  { id: "labs", label: "Labs" },
  { id: "relationships", label: "Relationships" },
];

const meta = {
  title: "Shared/Sticky section nav",
  component: StickySectionNav,
  tags: ["autodocs"],
  parameters: {
    layout: "fullscreen",
    a11y: {
      // The rail is mounted without the AppShell that supplies <main>/<h1>, exactly like the
      // page stories — relax only those shell-level rules.
      rules: {
        "landmark-one-main": { enabled: false },
        "page-has-heading-one": { enabled: false },
      },
    },
  },
  args: { items: ITEMS },
  decorators: [
    (Story) => (
      <div className="bg-background px-4 py-6 sm:px-7">
        <Story />
      </div>
    ),
  ],
} satisfies Meta<typeof StickySectionNav>;

export default meta;
type Story = StoryObj<typeof meta>;

/** The rail over a set of plain sections — one chip per section, each an anchor to its id. */
export const Default: Story = {
  render: (args) => (
    <>
      <StickySectionNav {...args} />
      {ITEMS.map((it) => (
        <section key={it.id} id={it.id} aria-label={it.label} className="mb-4 scroll-mt-32">
          <SectionCard label={it.label}>
            <p className="py-2 text-sm text-muted-foreground">{it.label} content.</p>
          </SectionCard>
        </section>
      ))}
    </>
  ),
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const nav = canvas.getByRole("navigation", { name: /sections on this page/i });
    // One anchor per section, and each points at that section's id — a chip that jumps to
    // nothing is the failure mode this guards.
    const chips = within(nav).getAllByRole("link");
    await expect(chips).toHaveLength(ITEMS.length);
    for (const it of ITEMS) {
      await expect(within(nav).getByRole("link", { name: it.label })).toHaveAttribute(
        "href",
        `#${it.id}`,
      );
      await expect(canvas.getByRole("region", { name: it.label })).toBeInTheDocument();
    }
    // Keyboard-reachable: the chips are real links, so Tab lands on the first one.
    chips[0].focus();
    await expect(chips[0]).toHaveFocus();
  },
};

/** How PersonPage wires it: `onNavigate` records the target, and each collapsed section
 *  re-mounts open once it IS the target. Monotonic, so nothing snaps shut again. */
function CollapsedSections({ items }: { items: SectionNavItem[] }) {
  const [opened, setOpened] = useState<string[]>([]);
  return (
    <>
      <StickySectionNav
        items={items}
        onNavigate={(id) => setOpened((prev) => (prev.includes(id) ? prev : [...prev, id]))}
      />
      {items.map((it) => {
        const open = opened.includes(it.id);
        return (
          <section key={it.id} id={it.id} aria-label={it.label} className="mb-4 scroll-mt-32">
            <Disclosure key={open ? `${it.id}:open` : it.id} defaultOpen={open} label={it.label}>
              <p className="text-sm text-muted-foreground">{it.label} content.</p>
            </Disclosure>
          </section>
        );
      })}
    </>
  );
}

/**
 * The collapsed-section contract: `onNavigate` fires with the target id BEFORE the scroll, so a
 * page whose lower-priority sections sit behind a `Disclosure` can expand the target and never
 * send the reader to a closed band.
 */
export const ExpandsCollapsedTarget: Story = {
  render: (args) => <CollapsedSections items={args.items} />,
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const labs = canvas.getByRole("region", { name: "Labs" });
    // Radix's Collapsible exposes the state, so a screen reader knows the section is closed.
    await expect(within(labs).getByRole("button", { name: /labs/i })).toHaveAttribute(
      "aria-expanded",
      "false",
    );
    await userEvent.click(
      within(canvas.getByRole("navigation", { name: /sections on this page/i })).getByRole("link", {
        name: "Labs",
      }),
    );
    await expect(within(labs).getByRole("button", { name: /labs/i })).toHaveAttribute(
      "aria-expanded",
      "true",
    );
    // The rail reflects the target in the URL hash; reset it so it can't leak into a later story.
    window.history.replaceState(null, "", window.location.pathname);
  },
};
