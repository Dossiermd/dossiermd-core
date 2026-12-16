import { readFileSync } from "node:fs";
import { expect, test, type Locator, type Page } from "@playwright/test";
import type { AxeResults } from "axe-core";

/** Finite animations (a dialog sliding in, a menu fading) move a control while it is measured, so a
 *  centre hit-test lands on the scrim. Geometry is read only once they end; bounded, so a stuck one
 *  fails by name. */
const SETTLE_ANIMATIONS = async (node: Element): Promise<void> => {
  const settled = Promise.all(node.ownerDocument.getAnimations()
    .filter(animation => animation.effect?.getComputedTiming().iterations !== Infinity)
    .map(animation => animation.finished.catch(() => undefined)));
  const stuck = new Promise<never>((_, reject) => setTimeout(
    () => reject(new Error("target check: animations did not finish within 5 s")), 5000));
  await Promise.race([settled, stuck]);
};

export async function expectTarget(target: Locator, minimum: number): Promise<void> {
  await expect(target).toBeVisible();
  await target.evaluate(SETTLE_ANIMATIONS);
  await target.scrollIntoViewIfNeeded();
  const hit = await target.evaluate(node => {
    const r = node.getBoundingClientRect();
    const center = node.ownerDocument.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
    return { role: node.getAttribute("role") ?? node.tagName.toLowerCase(),
      name: node.getAttribute("aria-label") ?? node.getAttribute("data-testid"),
      width: r.width, height: r.height, reachable: center === node || node.contains(center) };
  });
  const label = JSON.stringify(hit);
  expect(hit.width, label).toBeGreaterThanOrEqual(minimum);
  expect(hit.height, label).toBeGreaterThanOrEqual(minimum);
  expect(hit.reachable, label).toBe(true);
}

export async function expectPrimaryNav(page: Page, count: number): Promise<void> {
  const exposed = page.getByRole("navigation", { name: "Primary", exact: true });
  await expect(exposed).toHaveCount(count);
  for (const nav of await exposed.all()) {
    const snapshot = await nav.ariaSnapshot();
    expect(snapshot).toContain('navigation "Primary"');
    await test.info().attach("primary-navigation", { body: snapshot, contentType: "text/plain" });
  }
}

/**
 * Every visible, enabled control under `root` is at least 24 px square and reachable at its centre
 * (WCAG 2.5.8). One page-side pass, not a Playwright round trip per control: a medication page
 * holds ~380 controls (the 52-week dose history grid) and this runs for every width and
 * appearance, which one-by-one calls cannot finish inside the test timeout. The checks are
 * `expectTarget`'s: scroll into view, size floor, and `elementFromPoint` at the centre.
 */
export async function expectStandaloneTargets(root: Locator): Promise<void> {
  await root.evaluate(SETTLE_ANIMATIONS);
  const failures = await root.evaluate((container, minimum) => {
    const selector = 'button, [role="button"], [role="menuitem"], [role="tab"], input:not([type="hidden"]), select, textarea, a[href], [data-standalone-target]';
    const found: string[] = [];
    for (const node of Array.from(container.querySelectorAll<HTMLElement>(selector))) {
      if (!node.checkVisibility({ visibilityProperty: true }) || !node.getClientRects().length) continue;
      if (node.matches(":disabled") || node.closest('[aria-disabled="true"]')) continue;
      const prose = node.matches("a") && !!node.closest("p, li")
        && !node.closest('nav, [role="navigation"], [role="menu"], [role="tablist"]')
        && !node.matches("[role], [data-standalone-target]") && getComputedStyle(node).display === "inline";
      if (prose) continue;
      node.scrollIntoView({ block: "center", inline: "center", behavior: "instant" });
      const r = node.getBoundingClientRect();
      const center = node.ownerDocument.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
      const reachable = center === node || node.contains(center);
      if (r.width < minimum || r.height < minimum || !reachable) {
        found.push(JSON.stringify({ role: node.getAttribute("role") ?? node.tagName.toLowerCase(),
          name: node.getAttribute("aria-label") ?? node.getAttribute("data-testid"), width: r.width, height: r.height, reachable }));
      }
    }
    return found;
  }, 24);
  expect(failures).toEqual([]);
}

export async function expectAxe(page: Page): Promise<void> {
  // A dialog or drawer still fading in is blended with its scrim, so axe would measure the
  // mid-fade colours (measured: 1.6-2.5:1 on a settled 7:1 label). Let finite animations end.
  // Bounded: a stuck animation fails here, by name, rather than as a misleading contrast result.
  await page.evaluate(async () => {
    const settled = Promise.all(document.getAnimations()
      .filter(animation => animation.effect?.getComputedTiming().iterations !== Infinity)
      .map(animation => animation.finished.catch(() => undefined)));
    const stuck = new Promise<never>((_, reject) => setTimeout(
      () => reject(new Error("expectAxe: animations did not finish within 5 s")), 5000));
    await Promise.race([settled, stuck]);
  });
  // Evaluate the installed engine without injecting a shipped script or relaxing CSP.
  await page.evaluate(readFileSync(new URL("../../node_modules/axe-core/axe.min.js", import.meta.url), "utf8"));
  const result = await page.evaluate(() => (window as unknown as {
    axe: { run(node: Document): Promise<AxeResults> };
  }).axe.run(document));
  // Any inherited contrast debt is reported, never silently exempted here.
  await test.info().attach("axe-rule-counts", { body: JSON.stringify(result.violations.map(v => ({ id: v.id, count: v.nodes.length }))), contentType: "application/json" });
  expect(result.violations.map(v => ({ id: v.id, count: v.nodes.length }))).toEqual([]);
}

export async function expectScrollbar(surface: Locator, scheme: "light" | "dark", highContrast = false): Promise<void> {
  await expect.poll(() => surface.evaluate(node => getComputedStyle(node).colorScheme)).toBe(scheme);
  // The surface overflows only once its content has rendered (a lazy page after a real sign-in).
  await expect.poll(() => surface.evaluate(node => node.scrollHeight > node.clientHeight)).toBe(true);
  const actual = await surface.evaluate(node => {
    const css = getComputedStyle(node);
    return { colors: css.scrollbarColor, width: css.scrollbarWidth, overflow: node.scrollHeight > node.clientHeight };
  });
  expect(actual.overflow).toBe(true);
  const colors = highContrast
    ? scheme === "dark" ? "rgb(255, 255, 255) rgb(22, 18, 14)" : "rgb(0, 0, 0) rgb(255, 255, 255)"
    : scheme === "dark" ? "rgb(184, 171, 155) rgb(33, 27, 22)" : "rgb(116, 107, 96) rgb(243, 239, 231)";
  expect(actual.colors).toBe(colors);
  expect(actual.width).toBe("auto");
}
