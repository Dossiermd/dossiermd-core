import { expect, test, type Page } from "@playwright/test";
import { addPerson, asUser, quickAdd, registerFreshUser, signIn } from "./helpers";
import { expectAxe, expectPrimaryNav, expectScrollbar, expectStandaloneTargets, expectTarget } from "./accessibility-assertions";
import type { DocumentCollection } from "../../src/lib/types";

test("compact Search meets 44 px and the full header fits 320 px", async ({ page, request }) => {
  const user = await registerFreshUser(request);
  await page.setViewportSize({ width: 320, height: 800 });
  await signIn(page, user);
  const search = page.getByRole("button", { name: "Search or jump to", exact: true });
  // boundingBox() does not wait: right after sign-in the shell may not have rendered yet.
  await expect(search).toBeVisible();
  const box = await search.boundingBox();
  expect(box).not.toBeNull();
  expect(box!.width).toBeGreaterThanOrEqual(44);
  expect(box!.height).toBeGreaterThanOrEqual(44);
  const header = page.locator("header").filter({ has: search });
  const geometry = await header.evaluate(node => {
    const rects = Array.from(node.querySelectorAll("button")).filter(button => button.getClientRects().length)
      .map(button => { const r = button.getBoundingClientRect(); return { left: r.left, right: r.right }; });
    return { width: node.clientWidth, scrollWidth: node.scrollWidth, rects };
  });
  expect(geometry.scrollWidth).toBeLessThanOrEqual(geometry.width);
  for (let i = 0; i < geometry.rects.length; i++) {
    expect(geometry.rects[i].left).toBeGreaterThanOrEqual(0);
    expect(geometry.rects[i].right).toBeLessThanOrEqual(320);
    if (i) expect(geometry.rects[i].left).toBeGreaterThanOrEqual(geometry.rects[i - 1].right);
  }
});

// WCAG reflow: text twice the size never makes the page itself scroll sideways.
test("Person page and header reflow at 200% text from 320 to 768 px", async ({ page, request }) => {
  const user = await registerFreshUser(request);
  const long = await addPerson(request, user, "Amina Ōkubo-Hasegawa 長谷川 Adeyemi-Thornton de la Fuente-Wolfeschlegel");
  await signIn(page, user);
  const overflow: string[] = [];
  for (const [person, id] of [["self", user.selfMemberId], ["long name", long]]) {
    await page.setViewportSize({ width: 1280, height: 1000 });
    await page.goto(`/people/${id}`);
    await expect(page.getByTestId("doctor.entry")).toBeVisible();
    // Every section open: a collapsed card is not laid out, so it could not overflow.
    const collapsed = page.locator("main section:has(> div > button[aria-expanded=false])");
    await expect(collapsed.first()).toBeVisible();
    while (await collapsed.count()) await collapsed.first().locator("> div > button[aria-expanded=false]").click();
    await expect(page.getByRole("button", { name: "Add results" })).toBeVisible();
    await expect(page.getByRole("button", { name: "Log measurement" })).toBeVisible();
    for (const scale of [100, 200]) {
      await page.evaluate((s) => { document.documentElement.style.fontSize = `${s}%`; }, scale);
      for (const width of [320, 390, 670, 768]) {
        await page.setViewportSize({ width, height: 1000 });
        const found = await page.evaluate(() => {
          const { scrollWidth, clientWidth } = document.documentElement;
          if (scrollWidth <= clientWidth) return null;
          const wide = Array.from(document.querySelectorAll("body *"))
            .filter((node) => node.getBoundingClientRect().right > clientWidth + 1)
            .slice(0, 5).map((node) => `${node.tagName}.${node.getAttribute("class") ?? ""}`);
          return `${scrollWidth}>${clientWidth} ${wide.join(" | ")}`;
        });
        if (found) overflow.push(`${person}, ${width} at ${scale}%: ${found}`);
      }
    }
  }
  expect(overflow).toEqual([]);
});

async function expectRouteHeading(page: Page, name?: string) {
  // First wait for the page itself: while it loads, the temporary heading is focused and would pass.
  await expect(page.getByRole("heading", { name: "Health record", exact: true })).toHaveCount(0);
  const heading = page.locator("main").getByRole("heading", { level: 1, ...(name ? { name, exact: true } : {}) });
  await expect(heading).toHaveCount(1);
  await expect(heading).toBeFocused();
}

test("target floors, long dialog title clearance and no-write Earlier across widths and appearances", async ({ page, request }) => {
  test.setTimeout(240_000);
  const user = await registerFreshUser(request);
  // The API's "today" is the real UTC date, so the browser clock follows it: a pinned date
  // would put the dose below on a day the server no longer counts as today. The dose is logged
  // a minute ago (a timestamped log, not a bare date) so it falls inside this browser's day.
  const now = new Date();
  const day = now.toISOString().slice(0, 10);
  await page.clock.setFixedTime(now);
  const api = asUser(request, user);
  const response = await api.post(`/families/${user.familyId}/supplements`, {
    data: { member_id: user.selfMemberId, kind: "medication", name: "Example target medicine", frequency: "daily", started_on: day } });
  expect(response.ok()).toBe(true);
  const medication = await response.json();
  const dose = await api.post(`/families/${user.familyId}/supplements/${medication.id}/log`, { data: { taken_at: new Date(now.getTime() - 60_000).toISOString() } });
  expect(dose.ok()).toBe(true);
  await signIn(page, user);
  await page.goto(`/medications/${user.selfMemberId}`);
  let writes = 0;
  page.on("request", r => { if (["POST", "PATCH", "DELETE"].includes(r.method()) && /supplements|measurements/.test(r.url())) writes++; });
  for (const width of [320, 360, 390, 430, 1280]) {
    await page.setViewportSize({ width, height: 900 });
    for (const enlarged of [false, true]) {
      for (const appearance of ["light", "dark", "high-contrast"] as const) {
        await page.evaluate(({ enlarged, appearance }) => {
          document.documentElement.style.fontSize = enlarged ? "24px" : "16px";
          document.documentElement.classList.toggle("dark", appearance === "dark");
          document.documentElement.classList.toggle("high-contrast", appearance === "high-contrast");
        }, { enlarged, appearance });
        await expectTarget(page.getByRole("button", { name: "Quick add", exact: true }), 44);
        const earlier = page.getByRole("button", { name: "Earlier…", exact: true });
        await expectTarget(earlier, 44);
        await earlier.click();
        await expectTarget(page.getByLabel("Date the dose was taken"), 44);
        await earlier.click();
        await expect(page.getByLabel("Date the dose was taken")).toBeHidden();
        await expectTarget(page.getByRole("button", { name: /^Remove dose/ }).first(), 24);
        await expectStandaloneTargets(page.locator("main"));
        await page.getByRole("button", { name: "Quick add", exact: true }).click();
        const menuItems = page.getByRole("menuitem");
        for (const item of await menuItems.all()) await expectTarget(item, 44);
        await expectStandaloneTargets(page.getByRole("menu"));
        await page.getByRole("menuitem", { name: "Log a reading", exact: true }).click();
        const dialog = page.getByRole("dialog", { name: "Record a measurement" });
        const heading = dialog.getByRole("heading");
        // Exercise the canonical title's wrapping without introducing product copy.
        await heading.evaluate(node => { node.textContent = "Record a measurement with a longer example title for target clearance"; });
        // Accessible dialog name now follows that title.
        const surface = page.getByRole("dialog", { name: /Record a measurement with/ });
        await expectTarget(surface.getByRole("button", { name: "Close", exact: true }), 44);
        const closeBox = await surface.getByRole("button", { name: "Close", exact: true }).boundingBox();
        const titleBox = await surface.getByRole("heading").boundingBox();
        expect(titleBox!.x + titleBox!.width).toBeLessThanOrEqual(closeBox!.x);
        await expectTarget(surface.getByRole("button", { name: "Now", exact: true }), 44);
        await surface.getByLabel("Date", { exact: true }).fill("2026-01-01");
        await surface.getByLabel("Time", { exact: true }).fill("08:00");
        await surface.getByRole("button", { name: "Now", exact: true }).click();
        await expect(surface.getByLabel("Date", { exact: true })).toHaveValue(day);
        await expect(surface.getByLabel("Time", { exact: true })).toHaveValue("");
        await expectStandaloneTargets(surface);
        await page.keyboard.press("Escape");
        expect(writes).toBe(0);
        if (width < 1024) {
          const menu = page.getByRole("button", { name: "Open menu", exact: true });
          await menu.click();
          await expectPrimaryNav(page, 1);
          const drawer = page.getByRole("dialog", { name: "Navigation", exact: true });
          await expectTarget(drawer.getByRole("button", { name: "Close menu", exact: true }), 44);
          const brandBox = await drawer.getByRole("link", { name: "DossierMD home" }).boundingBox();
          const closeBox = await drawer.getByRole("button", { name: "Close menu", exact: true }).boundingBox();
          expect(brandBox!.x + brandBox!.width <= closeBox!.x || brandBox!.y + brandBox!.height <= closeBox!.y).toBe(true);
          await expectStandaloneTargets(drawer);
          await page.keyboard.press("Escape");
          await expect(menu).toBeFocused();
          await expectPrimaryNav(page, 0);
        } else await expectPrimaryNav(page, 1);
      }
    }
  }
  const logged = page.waitForResponse(r => r.request().method() === "POST" && r.url().endsWith(`/supplements/${medication.id}/log`));
  await page.getByRole("button", { name: "Log dose", exact: true }).click();
  expect((await logged).ok()).toBe(true);
  expect(writes).toBe(1);
});

test("Cornerstone long study title stays outside the Close hit rectangle", async ({ page, request }) => {
  const user = await registerFreshUser(request);
  const now = new Date();
  const study: DocumentCollection = {
    id: "11111111-1111-4111-8111-111111111111", member_id: user.selfMemberId,
    name: "Example scan study with a very long title for close-button clearance ".repeat(4).trim(),
    document_type: "imaging", collection_date: now.toISOString().slice(0, 10), document_count: 0,
    size_bytes: 0, created_at: now.toISOString(), linked_record_ids: [],
  };
  const path = `/families/${user.familyId}/collections`;
  // A collection carries no scan status of its own (the list DTO has none), so the viewer opens only
  // from the study's page, which derives it from the files: one approved, non-image file ("clean"),
  // so no codec or medical bytes are needed and the viewer still opens on its header.
  const file = {
    id: "22222222-2222-4222-8222-222222222222", member_id: user.selfMemberId, collection_id: study.id,
    filename: "readme.txt", content_type: "text/plain", size_bytes: 1, document_type: "imaging",
    document_date: null, exclude_from_processing: false, parse_status: "skipped", extracted_count: 0,
    created_at: study.created_at, linked_record_ids: [], tags: [], scan_status: "clean", file_available: true,
  };
  // Only the study read is synthetic; exercise the built collection page → real viewer dialog.
  await page.route(url => url.pathname.endsWith(path) || url.pathname.endsWith(`${path}/${study.id}`), route =>
    route.fulfill({ json: new URL(route.request().url()).pathname.endsWith(path) ? [study] : { ...study, document_count: 1, documents: [file] } }));
  await signIn(page, user);
  await page.goto(`/collections/${study.id}`);
  await page.getByRole("button", { name: "Advanced viewer", exact: true }).click();
  const dialog = page.getByRole("dialog");
  const title = dialog.getByRole("heading", { level: 2 });
  await expect(title).toHaveText(study.name);
  for (const width of [320, 360, 390, 430, 1280]) {
    await page.setViewportSize({ width, height: 900 });
    for (const rootSize of [12, 16, 24]) {
      await page.evaluate(size => { document.documentElement.style.fontSize = `${size}px`; }, rootSize);
      const close = dialog.getByRole("button", { name: "Close", exact: true });
      await expectTarget(close, 44);
      const titleBox = await title.boundingBox();
      const closeBox = await close.boundingBox();
      expect(titleBox).not.toBeNull();
      expect(closeBox).not.toBeNull();
      expect(titleBox!.x + titleBox!.width).toBeLessThanOrEqual(closeBox!.x);
    }
  }
  await page.keyboard.press("Escape");
  await expect(dialog).toBeHidden();
});

test("drawer has one exposed nav, traps Tab, returns on dismissal and survives resize and Back", async ({ page, request }) => {
  const user = await registerFreshUser(request);
  await page.setViewportSize({ width: 390, height: 800 });
  await signIn(page, user);
  const trigger = page.getByRole("button", { name: "Open menu", exact: true });
  await expectPrimaryNav(page, 0);
  for (const close of ["Escape", "Close menu", "backdrop"]) {
    await trigger.click();
    const drawer = page.getByRole("dialog", { name: "Navigation", exact: true });
    await expectPrimaryNav(page, 1);
    await expect(page.getByRole("button", { name: "Quick add", exact: true })).toHaveCount(0);
    const links = drawer.getByRole("link");
    await links.last().focus();
    await page.keyboard.press("Tab");
    expect(await drawer.evaluate(node => node.contains(document.activeElement))).toBe(true);
    await page.keyboard.press("Shift+Tab");
    await expect(links.last()).toBeFocused();
    if (close === "backdrop") await page.mouse.click(380, 400);
    else if (close === "Escape") await page.keyboard.press("Escape");
    else await drawer.getByRole("button", { name: close }).click();
    await expect(drawer).toBeHidden(); await expect(trigger).toBeFocused();
  }
  // The drawer is already closed: no close-autofocus event will fire on this resize.
  await page.setViewportSize({ width: 1280, height: 800 });
  await expectPrimaryNav(page, 1);
  await expect(page.getByRole("navigation", { name: "Primary" }).locator('[aria-current="page"]').first()).toBeFocused();
  await page.setViewportSize({ width: 390, height: 800 });
  await expect(trigger).toBeFocused();
  await trigger.click();
  await page.setViewportSize({ width: 1280, height: 800 });
  await expect(page.getByRole("dialog", { name: "Navigation" })).toBeHidden();
  await expectPrimaryNav(page, 1);
  await expect(page.getByRole("navigation", { name: "Primary" }).locator('[aria-current="page"]').first()).toBeFocused();
  await page.setViewportSize({ width: 390, height: 800 });
  await expectPrimaryNav(page, 0);
  await expect(trigger).toBeFocused();
  await trigger.click();
  await page.getByRole("dialog", { name: "Navigation" }).getByRole("link", { name: "Measurements", exact: true }).click();
  await expectRouteHeading(page);
  await page.setViewportSize({ width: 1280, height: 800 });
  const nav = page.getByRole("navigation", { name: "Primary" });
  await expect(nav.getByRole("link", { name: "Measurements", exact: true })).toHaveAttribute("aria-current", "page");
  await expect(nav.getByRole("link", { name: "Home", exact: true })).not.toHaveAttribute("aria-current", "page");
  await page.goto(`/measurements/${user.selfMemberId}`);
  await expect(nav.getByRole("link", { name: "Measurements", exact: true })).toHaveAttribute("aria-current", "page");
  await page.goBack();
  await page.setViewportSize({ width: 390, height: 800 });
  await trigger.click();
  await page.goBack();
  await expect(page.getByRole("dialog", { name: "Navigation" })).toBeHidden();
  await expectRouteHeading(page);
  await page.setViewportSize({ width: 1280, height: 800 });
  await expect(nav.getByRole("link", { name: "Home", exact: true })).toHaveAttribute("aria-current", "page");
  await page.setViewportSize({ width: 390, height: 800 });
  await trigger.click();
  await page.getByRole("dialog", { name: "Navigation" }).getByRole("link", { name: "Help center", exact: true }).click();
  await expect(page.getByRole("dialog", { name: "Navigation" })).toBeHidden();
  await expectRouteHeading(page);
});

test("Back from Settings features dismisses the drawer on a hash-only transition", async ({ page, request }) => {
  const user = await registerFreshUser(request);
  await page.setViewportSize({ width: 390, height: 800 });
  await signIn(page, user);
  await page.goto("/settings");
  const trigger = page.getByRole("button", { name: "Open menu", exact: true });
  await trigger.click();
  await page.getByRole("dialog", { name: "Navigation" }).getByRole("link", { name: "More features" }).click();
  await expect(page).toHaveURL(/\/settings#features$/);
  await expectRouteHeading(page);
  await trigger.click();
  await page.goBack();
  await expect(page).toHaveURL(/\/settings$/);
  await expect(page.getByRole("dialog", { name: "Navigation" })).toBeHidden();
  await expectRouteHeading(page);
});

test("document, sidebar, drawer and dropdown scrollbars follow theme and system preferences", async ({ page, request }) => {
  const user = await registerFreshUser(request);
  await page.setViewportSize({ width: 1280, height: 400 });
  await signIn(page, user);
  await page.goto("/help/integrations-overview");
  const documentSurface = page.locator("html");
  const sidebar = page.locator("aside .dmd-scroll-surface");
  for (const scheme of ["light", "dark"] as const) {
    for (const highContrast of [false, true]) {
      await page.evaluate(({ scheme, highContrast }) => {
        document.documentElement.classList.toggle("dark", scheme === "dark");
        document.documentElement.classList.toggle("high-contrast", highContrast);
      }, { scheme, highContrast });
      await expectScrollbar(documentSurface, scheme, highContrast);
      await expectScrollbar(sidebar, scheme, highContrast);
      await page.setViewportSize({ width: 390, height: 400 });
      await page.getByRole("button", { name: "Open menu" }).click();
      const drawer = page.getByRole("dialog", { name: "Navigation" }).locator(".dmd-scroll-surface");
      await expectScrollbar(drawer, scheme, highContrast);
      const previous = await drawer.evaluate(node => node.scrollTop);
      await drawer.getByRole("link").last().focus();
      expect(await drawer.evaluate(node => node.scrollTop)).toBeGreaterThan(previous);
      await page.keyboard.press("Escape");
      await page.getByRole("button", { name: "Quick add", exact: true }).click();
      await expectScrollbar(page.getByRole("menu"), scheme, highContrast);
      await page.keyboard.press("Escape");
      await page.setViewportSize({ width: 1280, height: 400 });
    }
  }
  await page.emulateMedia({ forcedColors: "active" });
  for (const surface of [documentSurface, sidebar]) await expect.poll(() => surface.evaluate(node => getComputedStyle(node).scrollbarColor)).toBe("auto");
  await page.screenshot({ path: test.info().outputPath("forced-colors-scrollbars.png") });
  await page.emulateMedia({ forcedColors: "none", contrast: "more" });
  await page.evaluate(() => document.documentElement.classList.remove("high-contrast"));
  await expect.poll(() => sidebar.evaluate(node => getComputedStyle(node).scrollbarColor)).toBe("auto");
  // Real theme preference changes, beyond the CSS-class matrix above.
  await page.emulateMedia({ contrast: "no-preference", colorScheme: "light" });
  await page.evaluate(() => localStorage.setItem("mm-theme", "system"));
  await page.reload();
  await expectScrollbar(sidebar, "light");
  await page.emulateMedia({ colorScheme: "dark" });
  await expectScrollbar(sidebar, "dark");
});

test("closed shell, open measurement and open Navigation retain axe landmark and name rules", async ({ page, request }) => {
  const user = await registerFreshUser(request);
  await page.setViewportSize({ width: 390, height: 800 });
  await signIn(page, user);
  await expectAxe(page);
  await quickAdd(page, "Log a reading");
  await expectAxe(page);
  await page.keyboard.press("Escape");
  await page.getByRole("button", { name: "Open menu" }).click();
  await expectAxe(page);
});
async function paletteNavigation(page: Page, destination: string) {
  await page.getByRole("button", { name: "Search or jump to", exact: true }).click();
  await page.getByRole("dialog", { name: "Search or jump to" }).getByRole("button", { name: destination, exact: true }).click();
}

test("Home → Person → Cycle → Home and Back focus each real h1", async ({ page, request }) => {
  const user = await registerFreshUser(request);
  const seeded = await asUser(request, user).post(`/families/${user.familyId}/measurements`, {
    data: { member_id: user.selfMemberId, metric_type: "weight", value: 83.2, unit: "kg", measured_at: new Date(Date.now() - 3_600_000).toISOString() },
  });
  expect(seeded.status()).toBe(201);
  await page.clock.setFixedTime(new Date());
  await signIn(page, user);
  await page.getByRole("link", { name: "Your profile", exact: true }).click();
  await expect(page).toHaveURL(url => url.pathname === `/people/${user.selfMemberId}`);
  await expectRouteHeading(page, user.displayName);
  await paletteNavigation(page, "Cycle");
  await expectRouteHeading(page, "Cycle");
  await page.getByRole("link", { name: "DossierMD home", exact: true }).click();
  await expectRouteHeading(page);
  await page.goBack(); await expectRouteHeading(page, "Cycle");
  await page.goBack(); await expectRouteHeading(page, user.displayName);
  await page.goBack(); await expectRouteHeading(page);
});

test("intimacy-only Cycle registers its real h1 and returns there after a detached launcher", async ({ page, request }) => {
  const user = await registerFreshUser(request);
  const profile = await asUser(request, user).patch(`/families/${user.familyId}/members/${user.selfMemberId}`, {
    data: { sex: "male" },
  });
  expect(profile.status()).toBe(200);
  await page.clock.setFixedTime(new Date());
  await signIn(page, user);
  await page.goto(`/intimacy/${user.selfMemberId}`);
  await expect(page.getByRole("heading", { name: "Intimacy", exact: true })).toBeVisible();
  await page.getByRole("link", { name: "DossierMD home", exact: true }).click();
  // Back only once Home has rendered and taken focus: a Back that races the click undoes the
  // navigation before React renders it, so there is no transition to move focus.
  await expectRouteHeading(page);
  await page.goBack(); await expectRouteHeading(page, "Intimacy");
  await quickAdd(page, "Log a reading");
  await page.getByRole("button", { name: "Quick add", exact: true, includeHidden: true }).evaluate(node => node.remove());
  await page.keyboard.press("Escape");
  await expectRouteHeading(page, "Intimacy");
});

for (const destination of ["home", "person", "cycle"] as const) {
  test(`detached measurement launcher restores the real ${destination} heading`, async ({ page, request }) => {
    const user = await registerFreshUser(request);
    const seeded = await asUser(request, user).post(`/families/${user.familyId}/measurements`, {
      data: { member_id: user.selfMemberId, metric_type: "weight", value: 83.2, unit: "kg", measured_at: new Date(Date.now() - 3_600_000).toISOString() },
    });
    expect(seeded.status()).toBe(201);
    await page.clock.setFixedTime(new Date());
    await signIn(page, user);
    if (destination === "person") await page.getByRole("link", { name: "Your profile", exact: true }).click();
    if (destination === "cycle") await paletteNavigation(page, "Cycle");
    await expect(page.locator("main").getByRole("heading", { level: 1 })).toHaveCount(1);
    await quickAdd(page, "Log a reading");
    await page.getByRole("button", { name: "Quick add", exact: true, includeHidden: true }).evaluate(node => node.remove());
    await page.keyboard.press("Escape");
    await expectRouteHeading(page);
  });
}
