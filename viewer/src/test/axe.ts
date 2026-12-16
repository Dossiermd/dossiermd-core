/**
 * The accessibility bar, enforced in jsdom.
 *
 * Web checks every story with axe (`@storybook/addon-a11y`); the viewer has no Storybook, so
 * its section tests run the same engine directly. The relaxations mirror web's
 * `pageParameters` exactly and for the same reason: a section is rendered here WITHOUT the
 * shell that provides `<main>`, the `h1` and the nav, so the document-level rules would fire
 * on the harness rather than on the page. Every control-level rule (button-name, label,
 * image-alt, link-name, aria-*) stays fully enforced — those are the ones that catch a real
 * bug, and CLAUDE.md makes them binding.
 */
import axe, { type Result, type RunOptions } from "axe-core";
import { expect } from "vitest";

const RULES: RunOptions["rules"] = {
  // Shell-level rules — the section renders without the Shell that carries <main>/h1/nav.
  "landmark-one-main": { enabled: false },
  "landmark-unique": { enabled: false },
  "landmark-no-duplicate-banner": { enabled: false },
  "page-has-heading-one": { enabled: false },
  "heading-order": { enabled: false },
  region: { enabled: false },
  // jsdom has no canvas, so axe cannot sample pixels — the check would be skipped anyway,
  // noisily. Contrast is carried by the shared token set, which web checks in a real browser.
  "color-contrast": { enabled: false },
};

function describeViolations(violations: Result[]): string {
  return violations
    .map((v) => `${v.id}: ${v.help}\n  ${v.nodes.map((n) => n.html).join("\n  ")}`)
    .join("\n");
}

/** Fail the test with the offending markup when a section trips an accessibility rule. */
export async function expectNoAxeViolations(container: HTMLElement): Promise<void> {
  // `iframes: false`: the viewer's only frame is the scriptless `sandbox=""` PDF preview
  // . axe can't run inside a frame that may not run scripts, and jsdom's frame
  // windows aren't children of the test window, so axe would throw rather than check it.
  // The frame ELEMENT is still checked from this document (`frame-title` included).
  const results = await axe.run(container, { rules: RULES, iframes: false });
  expect(describeViolations(results.violations)).toBe("");
}
