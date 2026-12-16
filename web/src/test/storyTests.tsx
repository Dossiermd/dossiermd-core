import { composeStories } from "@storybook/react";
import { cleanup, render } from "@testing-library/react";
import axe from "axe-core";
import type { ComponentType } from "react";
import { afterEach, describe, expect, it } from "vitest";

/**
 * Shared portable-stories runner. Given the glob-imported *.stories.tsx modules, it composes
 * every story and, in jsdom, mounts it → runs its `play` interaction → axe-checks it for a11y.
 * This turns the Storybook stories into CI-enforced interaction + a11y tests AND lifts component
 * coverage during `test:coverage`.
 *
 * Split by area (components vs pages — see stories.test.tsx / stories.pages.test.tsx) so vitest
 * isolates them in separate workers; heavy full-page jsdom trees would otherwise accumulate
 * alongside the primitive stories and exhaust memory.
 *
 * Real-browser colour-contrast is checked separately by scripts/check-contrast.mjs — jsdom can't
 * compute layout/colour, so that rule (and the page-level `region` rule) is disabled here.
 */
type RuleOverrides = Record<string, { enabled: boolean }>;

/**
 * Per-story budget. A full PAGE story mounts the whole tree in jsdom, runs its `play`
 * interaction, then axe-checks the entire document — the heaviest of them (Immunizations)
 * already sat at ~4.7s against vitest's 5s default, so any added story in the same worker
 * tipped it into a spurious "Test timed out" that had nothing to do with the code under
 * test. The budget is generous on purpose: it is a runaway backstop, not a perf assertion.
 */
const STORY_TIMEOUT_MS = 20_000;

async function expectAccessible(root: Element, extraRules: RuleOverrides = {}): Promise<void> {
  const { violations } = await axe.run(root, {
    rules: {
      "color-contrast": { enabled: false },
      region: { enabled: false },
      // Per-story overrides (parameters.a11y.rules) — e.g. pageParameters relaxes the
      // shell-level landmark/heading rules that mis-fire when a page renders in isolation.
      ...extraRules,
    },
  });
  const summary = violations.map((v) => `  • ${v.id}: ${v.help} (${v.nodes.length} node/s)`);
  expect(violations, `Accessibility violations:\n${summary.join("\n")}`).toHaveLength(0);
}

// A composed story is a renderable component that may carry a `play` interaction test and
// Storybook parameters (we read `a11y` to let a story opt out of / tune the axe pass).
type ComposedStory = ComponentType & {
  play?: (context: { canvasElement: HTMLElement }) => Promise<void> | void;
  parameters?: { a11y?: { disable?: boolean; rules?: RuleOverrides } };
};

export function runStoryTests(storyModules: Record<string, unknown>): void {
  afterEach(() => {
    cleanup();
    // Clear persisted state between stories so it can't leak across them. ActiveMemberProvider
    // and UnitProvider persist the selected member/unit to localStorage, so a story that routes
    // to a different person (e.g. a child-centric page) would otherwise change the active member
    // for a later story that expects the self member — a flaky, order-dependent failure.
    localStorage.clear();
    sessionStorage.clear();
    // Reset axe's module-level "running" flag. A story killed by the per-test timeout dies
    // INSIDE `axe.run()` and never clears it, so the NEXT story fails at `expectAccessible`
    // with "Axe is already running" — one slow story reporting two failures, the second in a
    // file nobody touched. Without this, a timeout doesn't just fail, it poisons its
    // neighbour. Belt-and-braces with STORY_TIMEOUT_MS: the budget makes a timeout unlikely,
    // this makes one honest when it happens.
    axe.teardown();
  });

  for (const [path, mod] of Object.entries(storyModules)) {
    const stories = composeStories(mod as Parameters<typeof composeStories>[0]) as unknown as Record<
      string,
      ComposedStory
    >;
    const entries = Object.entries(stories);
    if (entries.length === 0) continue;

    describe(path.replace(/^\.\//, ""), () => {
      for (const [name, Story] of entries) {
        it(`${name}: renders, plays, and is accessible`, async () => {
          const { container } = render(<Story />);
          // Run the story's interaction test, if it defines one.
          await Story.play?.({ canvasElement: container });
          const a11y = Story.parameters?.a11y;
          // A story can opt out entirely (still rendered + played, catching crashes).
          if (a11y?.disable) return;
          // axe the whole document so portaled content (Dialog/Dropdown) is included.
          await expectAccessible(document.body, a11y?.rules);
        }, STORY_TIMEOUT_MS);
      }
    });
  }
}
