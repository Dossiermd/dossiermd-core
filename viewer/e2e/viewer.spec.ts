/**
 * The archive, opened the way it is meant to be opened: a folder on disk, `file://`, a real
 * browser, no server anywhere.
 *
 * Everything else in this package is tested in jsdom, which is the right tool for what a
 * component renders — and the wrong one for the three things an archive actually stands or
 * falls on. jsdom executes no injected `<script>`, so the shard protocol never runs; it
 * resolves no relative asset, so a document, a photo or a preview PNG is never really fetched;
 * and it has no `file://` origin, so nothing proves the bundle isn't quietly relying on a
 * server. This suite is the answer to "does the thing we hand people work when they double
 * click it".
 *
 * Every test opens `.e2e-archive/`, assembled by `scripts/assemble-fixture-archive.mjs` to the
 * layout `app/export/portable.py` writes. The `problems` fixture is `auto`, so EVERY test in
 * this file also asserts the page raised no uncaught error and logged nothing to
 * `console.error` — an archive that renders while complaining is not an archive that works.
 */
import { expect, test as base, type Locator, type Page } from "@playwright/test";
import { existsSync, readFileSync, unlinkSync, writeFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import type { BootPayload, ShardPayload } from "../src/data/contract";
import { readShardDelivery } from "./shards";

const ARCHIVE_DIR = new URL("../.e2e-archive/", import.meta.url);
const ARCHIVE_URL = new URL("index.html", ARCHIVE_DIR).href;
const BOOT_JS = fileURLToPath(new URL("viewer/data/boot.js", ARCHIVE_DIR));

const fixture = <T,>(name: string): T =>
  JSON.parse(readFileSync(fileURLToPath(new URL(`../fixtures/${name}.json`, import.meta.url)), "utf8"));

interface Doc {
  id: string;
  filename: string;
  file_path: string;
  content_type: string;
  collection_id: string | null;
}
const EXPLANATIONS = fixture<{ id: string; result: { comparison?: unknown; sources: { source: { id: string; kind: string }; occurred_on: string; blocks: { id: string; text: string; field_path: string }[] }[] } }[]>("record_explanations");
const SAVED_EXPLANATION = EXPLANATIONS.find(row => !row.result.comparison)!;
const DOCUMENTS = fixture<Doc[]>("documents");
const RECORDS = fixture<{ id: string; title: string }[]>("records");
const COLLECTIONS = fixture<{ id: string; name: string }[]>("collections");
const PDF = DOCUMENTS.find((d) => d.content_type === "application/pdf")!;
const IMAGE = DOCUMENTS.find((d) => d.content_type === "image/png")!;
const DICOM = DOCUMENTS.find((d) => d.content_type === "application/dicom")!;

/** Every test gets a page whose console is asserted clean when it ends. */
const test = base.extend<{ problems: string[] }>({
  problems: [
    async ({ page }, use) => {
      const problems: string[] = [];
      page.on("pageerror", (error) => problems.push(`pageerror: ${error.message}`));
      page.on("console", (message) => {
        if (message.type() === "error") problems.push(`console.error: ${message.text()}`);
      });
      await use(problems);
      expect(problems.join("\n"), "the archive logged errors while rendering").toBe("");
    },
    { auto: true },
  ],
});

/** Open the archive at a hash address and wait until the app has actually rendered. */
async function open(page: Page, hash = ""): Promise<void> {
  await page.goto(hash ? `${ARCHIVE_URL}#${hash}` : ARCHIVE_URL);
  await expect(page.getByRole("status")).toContainText("Read-only copy of");
}

/** Move within the already-open app — a hash change, not a reload, exactly as a click does. */
async function go(page: Page, hash: string): Promise<void> {
  await page.evaluate((next) => {
    window.location.hash = next;
  }, hash);
}

const main = (page: Page) => page.locator("main#main");
const primaryNav = (page: Page) => page.getByRole("navigation", { name: "Primary" });

test("schema-4 withheld intake stays omitted after show all while permitted history opens offline", async ({ page }) => {
  const originalBoot = readFileSync(BOOT_JS, "utf8");
  const delivery = JSON.parse(originalBoot.slice(originalBoot.indexOf("push(") + 5, originalBoot.lastIndexOf(");")));
  const boot = delivery[2];
  const intakeIndex = boot.datasets.find((entry: { key: string }) => entry.key === "intake_submissions");
  // A real denied archive carries no intake shard at all. Preserve the fixture's bytes so
  // subsequent schema-3 cases still exercise the unmodified legacy archive.
  const intakeFiles = intakeIndex.files.map((name: string) => {
    const path = fileURLToPath(new URL(`viewer/data/${name}`, ARCHIVE_DIR));
    return { path, bytes: readFileSync(path) };
  });
  boot.manifest.schema_version = 4;
  boot.manifest.dataset_omissions = { intake_submissions: "not_authorized" };
  boot.manifest.counts.intake_submissions = 0;
  intakeIndex.rows = 0;
  intakeIndex.files = [];
  const requests: string[] = [];
  page.on("request", request => {
    if (/^https?:/.test(request.url()) || request.url().includes("intake_submissions-")) requests.push(request.url());
  });
  await page.addInitScript(() => {
    window.fetch = () => { throw new Error("Offline archives must not fetch"); };
    XMLHttpRequest.prototype.open = () => { throw new Error("Offline archives must not use XHR"); };
  });
  try {
    for (const { path } of intakeFiles) unlinkSync(path);
    writeFileSync(BOOT_JS, `${originalBoot.slice(0, originalBoot.indexOf("push(") + 5)}${JSON.stringify(delivery)});`);
    const member = fixture<{ id: string }[]>("members")[0];
    await open(page, `/person/${member.id}`);
    const notice = "Health-history questionnaires were not included because this export was not authorized to contain them.";
    await expect(main(page).getByText(notice)).toBeVisible();
    await page.getByRole("button", { name: /sections? hidden — show/ }).click();
    await expect(main(page).getByText(notice)).toBeVisible();
    await expect(main(page).getByRole("columnheader", { name: "Answered" })).toHaveCount(0);
    await expect(main(page)).toContainText("Asthma");
    // The fixture switches Cycle off in the live snapshot; its permitted archived rows
    // are still complete and readable after the user reveals hidden sections.
    expect(boot.viewer_context.flags.cycle).toBe(false);
    await go(page, "/cycle");
    await expect(main(page).getByRole("heading", { level: 1 })).toContainText("Cycle");
    await expect(main(page).getByRole("cell", { name: "Heavy", exact: true }).first()).toBeVisible();
    await go(page, `/person/${member.id}`);
    await expect(main(page).getByText(notice)).toBeVisible();
    expect(requests).toEqual([]);
  } finally {
    writeFileSync(BOOT_JS, originalBoot);
    for (const { path, bytes } of intakeFiles) writeFileSync(path, bytes);
  }
});

test.describe("the archive over file://", () => {
  for (const variant of ["canonical", "legacy"]) {
    test(`reads checked ${variant} measurements and preserves originals without network`, async ({ page }) => {
      const external: string[] = [];
      await page.route(/^https?:/, async route => {
        external.push(route.request().url());
        await route.abort();
      });
      const url = new URL(`${variant}/index.html`, ARCHIVE_DIR).href;
      await page.goto(`${url}#/measurements/blood_glucose`);
      // The deep-linked page also announces "Loading readings…" as a status while shards load.
      await expect(page.getByRole("status").filter({ hasText: "Read-only copy of" })).toBeVisible();
      await expect(main(page).getByRole("img", { name: /Blood glucose over time\. 5 points/ })).toBeVisible();
      await expect(main(page)).toContainText("Blood glucose (mmol/L)");
      await expect(main(page).getByRole("heading", { name: "Original readings" })).toBeVisible();
      await expect(main(page)).toContainText("90.091 mg/dL");
      await expect(main(page)).toContainText("999 cups");
      await expect(main(page)).toContainText("5 eligible readings · 1 excluded");
      await expect(main(page)).toContainText("Unit needs review — excluded from calculations");
      await expect(main(page)).toContainText("Summary unavailable");
      await go(page,"/report");
      await main(page).getByRole("button", { name: "Build report" }).click();
      await expect(main(page)).toContainText("5 eligible readings · 1 excluded");
      await expect(main(page)).not.toContainText("Combined oral contraceptive");
      await expect(main(page)).not.toContainText("Counselling notes");
      await page.emulateMedia({ media: "print" });
      await expect(page.getByRole("heading", { name: /Measurements & vitals/ })).toBeVisible();
      await expect(primaryNav(page)).toBeHidden();
      await page.emulateMedia({ media: "screen" });
      await go(page,"/hubs/r%3A0a0b0101-0000-4000-8000-000000000101%3A0");
      await expect(main(page)).toContainText("66.5 kg");
      await expect(main(page).getByRole("tab", { name: "90D", selected: true })).toBeVisible();
      expect(external).toEqual([]);
    });
  }
  for (const mode of ["contrast", "motion"] as const) {
    test(`calendar date inspection and keyboard ${mode} stay offline`, async ({page}) => {
      await page.clock.install({time: new Date("2026-09-07T12:00:00Z")});
      await page.emulateMedia(mode === "contrast" ? {forcedColors: "active", contrast: "more"} : {reducedMotion: "reduce"});
      const network: string[] = [];
      page.on("request", request => { if (/^https?:/.test(request.url())) network.push(request.url()); });
      await open(page, "/calendar");
      const grid = page.getByRole("grid");
      await expect(grid.getByRole("row")).toHaveCount(6);
      await expect(grid.getByRole("gridcell")).toHaveCount(42);
      await expect(grid.locator('button[tabindex="0"]')).toHaveCount(1);
      // An interior cell avoids depending on which fixture event is newest.
      const origin = grid.locator("button").nth(17);
      const originalDate = (await origin.getAttribute("data-date"))!;
      await origin.focus();
      expect(await origin.evaluate(el => getComputedStyle(el).outlineStyle)).not.toBe("none");
      await page.keyboard.press("ArrowRight");
      await expect(grid.locator("button").nth(18)).toBeFocused();
      await page.keyboard.press("ArrowUp");
      await expect(grid.locator("button").nth(11)).toBeFocused();
      await page.keyboard.press("Home"); await expect(grid.locator("button").nth(7)).toBeFocused();
      await page.keyboard.press("End"); await expect(grid.locator("button").nth(13)).toBeFocused();
      await origin.focus();
      await page.keyboard.press("PageDown");
      await page.keyboard.press("PageUp");
      await expect(grid.locator(`[data-date="${originalDate}"]`)).toBeFocused();
      await page.keyboard.press("Enter");
      const sheet = page.getByRole("dialog");
      await expect(sheet).toContainText(/\d+ events?/);
      await expect(sheet.getByRole("button")).toHaveCount(2); // Go back and the shared Close affordance.
      if (mode === "motion") expect(await sheet.evaluate(el => getComputedStyle(el).animationName)).toBe("none");
      await page.keyboard.press("Escape");
      await expect(grid.locator(`[data-date="${originalDate}"]`)).toBeFocused();
      await page.keyboard.press("Space");
      await sheet.getByRole("button", {name: "Go back"}).click();
      await expect(grid.locator(`[data-date="${originalDate}"]`)).toBeFocused();
      await page.keyboard.press("Tab");
      expect(await grid.evaluate(el => el.contains(document.activeElement))).toBe(false);
      await grid.locator('button[tabindex="0"]').focus();
      await page.keyboard.press("Shift+Tab");
      expect(await grid.evaluate(el => el.contains(document.activeElement))).toBe(false);
      expect(network).toEqual([]);
      await page.screenshot({path: test.info().outputPath(`calendar-${mode}.png`), fullPage: true});
    });
  }

  test("shows year and unknown allergy dates over file:// without network", async ({ page }) => {
    const external: string[] = [];
    page.on("request", request => { if (/^https?:/.test(request.url())) external.push(request.url()); });
    await page.route(/^https?:/, route => route.abort());
    await open(page, "/allergies");
    for (const [title, label] of [
      ["Year allergy", "2015"], ["Approximate-year allergy", "Around 2015"],
      ["Unknown-date allergy", "Date unknown"],
    ]) {
      const card = main(page).locator(".bg-card").filter({ has: page.getByText(title, { exact: true }) });
      await expect(card).toHaveCount(1);
      await expect(card).toContainText(label);
      await expect(card).not.toContainText("2015-01-01");
    }
    expect(external).toEqual([]);
  });

  test("opens a hub with the app's own tiles, over file://, and switches its window", async ({ page }) => {
    await open(page, "/hubs");
    await main(page).getByRole("link", { name: /Asthma/ }).click();
    // The virtual id's colons are encoded, and the hash route still resolves.
    await expect(page).toHaveURL(/#\/hubs\/r%3A0a0b0101/);
    await expect(main(page).getByRole("heading", { level: 1 })).toContainText("Asthma");
    await expect(main(page)).toContainText("66.5 kg");
    await expect(main(page)).toContainText("Not enough overlapping days yet — 10 of 14.");
    await main(page).getByRole("tab", { name: "1Y" }).click();
    await expect(main(page)).toContainText("Ask about the new inhaler.");
    // A chart tile names its axes (the binding chart convention), offline too.
    await expect(main(page).getByRole("img", { name: /Weight/ }).first()).toBeVisible();
  });


  test("compares the diary only with the archive's frozen upper-limit reference, food only", async ({ page }) => {
    // Recorded food only, never a supplement estimate, and the reference the
    // archive was exported with — the fixture manifest carries the literal NIH/FNB rows.
    await open(page, "/nutrition");
    await expect(main(page).getByText("Recorded intake · Food only")).toBeVisible();
    await expect(main(page).getByText("Supplement intake is not included in this view.")).toBeVisible();
    await expect(main(page)).not.toContainText("Estimated from recorded doses and current label");
    await expect(main(page)).not.toContainText("Upper-limit reference unavailable in this archive");
  });

  test("says whose copy it is, when it was taken, and offers the app's own menu", async ({
    page,
  }) => {
    await open(page);

    // The two facts the banner exists to keep a reader from being wrong about.
    await expect(page.getByRole("status")).toContainText("Read-only copy of Rivera");
    await expect(page.getByRole("status")).toContainText("2026");
    // The title is the family's, filled into the committed page by the exporter.
    await expect(page).toHaveTitle("Rivera");

    // The app's grouped nav, minus the groups that mean nothing in a copy.
    const nav = primaryNav(page);
    for (const group of ["Track", "Records", "Schedule", "Data"]) {
      await expect(nav.getByText(group, { exact: true }), group).toBeVisible();
    }
    await expect(nav.getByText("Sharing", { exact: true })).toHaveCount(0);
  });

  test("lays out a treatment course as it stood on the export day", async ({ page }) => {
    // The cycle-by-cycle table is the thing the archive has always done better than the live
    // app (the 2026-08-25 audit found the app showed no schedule at all, and both now share
    // `cycleSchedule` from web/src/lib). Offline it must be evaluated AS OF THE EXPORT DATE:
    // "C3D8" is only true on one day, and a copy read a year later must not pretend the
    // course kept running.
    await open(page, "/treatments");

    // Exact: "Loading treatments…" is a heading too while the shard loads.
    await expect(main(page).getByRole("heading", { name: "Treatment cycles", exact: true })).toBeVisible();
    await expect(main(page).getByText("Allergy immunotherapy")).toBeVisible();

    // Each planned cycle, with its own first and last day — and exactly one marked as where
    // the person stood when the archive was taken.
    const table = main(page).getByRole("table").first();
    await expect(table.getByRole("columnheader", { name: "Cycle" })).toBeVisible();
    await expect(table.getByRole("columnheader", { name: "Day 1" })).toBeVisible();
    await expect(table.getByRole("columnheader", { name: "Last day" })).toBeVisible();
    await expect(table.getByRole("row")).toHaveCount(7); // 6 planned cycles + the header
    await expect(table.getByText(/at export/)).toHaveCount(1);
  });

  test("keeps a private regimen out of the archive's own report", async ({ page }) => {
    // An archive is the owner's copy, so it CARRIES everything — but a report built from it
    // is still a report, and a regimen name is a diagnosis. The Tier-2 opt-out has to hold on
    // the offline path exactly as it does on the server (`report_share.collect_treatments`).
    await open(page, "/treatments");
    await expect(main(page).getByText("Private regimen")).toBeVisible();

    // The report reads nothing until asked (it can touch every dataset in the archive).
    await go(page, "/report");
    await main(page).getByRole("button", { name: "Build report" }).click();

    await expect(page.getByRole("heading", { name: "Treatment cycles" })).toBeVisible();
    await expect(main(page)).toContainText("Allergy immunotherapy");
    await expect(main(page).getByText("Private regimen")).toHaveCount(0);
  });

  test("hides what the exporting user hid, and shows it anyway on request", async ({ page }) => {
    await open(page);
    const nav = primaryNav(page);
    // The fixture snapshot hides `insurance` outright and switches `cycle` off.
    await expect(nav.getByRole("link", { name: "Insurance" })).toHaveCount(0);

    const reveal = page.getByRole("button", { name: /sections? hidden — show/ });
    await expect(reveal).toBeVisible();
    await reveal.click();

    // Back, and badged as something the export had switched off — not silently restored.
    const insurance = nav.getByRole("link", { name: /Insurance/ });
    await expect(insurance).toBeVisible();
    await expect(insurance).toContainText("hidden");

    // The page itself says so too, so a bookmark into a hidden section is never a blank.
    await go(page, "/insurance");
    await expect(main(page).getByRole("heading", { level: 1 })).toHaveText("Insurance");

    await page.getByRole("button", { name: "Hide again" }).click();
    await expect(nav.getByRole("link", { name: /Insurance/ })).toHaveCount(0);
    await expect(main(page)).toContainText("Insurance was hidden");
    await expect(main(page).getByRole("button", { name: "Show it anyway" })).toBeVisible();
  });

  test("charts a metric with both axes named", async ({ page }) => {
    await open(page, "/measurements");
    // Reached the way a reader reaches it: the series tile, not a typed address.
    await main(page).getByRole("link").filter({ hasText: "Weight" }).first().click();
    await expect(page).toHaveURL(/#\/measurements\/weight$/);

    // The chart is a real SVG with a text alternative (CLAUDE.md makes both binding) …
    const chart = page.getByRole("img", { name: /Weight over time/ });
    await expect(chart).toBeVisible();
    expect(await chart.evaluate((node) => node.tagName.toLowerCase())).toBe("svg");
    // … and BOTH axis titles are drawn, not just the tick labels.
    await expect(chart).toContainText("Weight (kg)");
    await expect(chart).toContainText("Date");
  });

  test("overlays the regimen under a chart, naming what was being taken", async ({ page }) => {
    await open(page, "/measurements");
    await main(page).getByRole("link").filter({ hasText: "Glucose" }).first().click();

    // The lane strip is its own SVG with its own accessible name — the plot's role="img"
    // silences anything nested inside it, so this label is all a screen reader gets.
    const strip = page.getByRole("img", { name: /^Regimen overlay/ });
    await expect(strip).toBeVisible();
    expect(await strip.evaluate((node) => node.tagName.toLowerCase())).toBe("svg");

    // It names the medication, and says the period is inferred rather than recorded (these
    // fixture rows predate the span history).
    await expect(strip).toHaveAttribute("aria-label", /Metformin/);
    await expect(strip).toHaveAttribute("aria-label", /period approximate/);

    // The legend names each lane visually, since the strip's marks are silent.
    await expect(main(page)).toContainText("Metformin 500 mg");

    // A "Keep private" medication IS shown here: an archive is the person's own copy of
    // record, and omitting their contraception would misrepresent the regimen.
    await expect(strip).toHaveAttribute("aria-label", /Combined oral contraceptive/);
  });

  test("resolves every file it points at, relative to wherever the folder sits", async ({
    page,
  }) => {
    // An image: the one asset whose successful load can be MEASURED rather than assumed.
    await open(page, `/documents/${IMAGE.id}`);
    const image = page.getByRole("img", { name: new RegExp(IMAGE.filename) });
    await expect(image).toBeVisible();
    expect(await image.evaluate((node: HTMLImageElement) => node.naturalWidth)).toBeGreaterThan(0);

    // A PDF: offered as the download it is, at the row's own archive-relative path, under the
    // opaque safe name — the original filename stays the visible label.
    await go(page, `/documents/${PDF.id}`);
    const save = page.getByRole("link", { name: new RegExp(`Save ${PDF.filename}`) });
    await expect(save).toHaveAttribute("download", `${PDF.id}.pdf`);
    await expect(save).toHaveAttribute("href", PDF.file_path);
    const resolved = await save.evaluate((node: HTMLAnchorElement) => node.href);
    expect(resolved).toBe(new URL(PDF.file_path, ARCHIVE_DIR).href);
    expect(existsSync(fileURLToPath(resolved))).toBe(true);

    // A scan: no browser can decode DICOM, so the study shows the exporter's pre-rendered
    // still — itself a relative path, from the boot payload rather than from a row.
    await go(page, `/collections/${DICOM.collection_id}`);
    await expect(main(page).getByRole("heading", { level: 1 })).toHaveText(COLLECTIONS[0].name);
    const preview = page.getByRole("img", { name: `Preview of ${DICOM.filename}` });
    await expect(preview).toBeVisible();
    expect(await preview.evaluate((node: HTMLImageElement) => node.naturalWidth)).toBeGreaterThan(0);
  });

  test("draws the family tree the archive's relationships describe", async ({ page }) => {
    await open(page, "/people");
    await expect(main(page)).toContainText("Maya Rivera");
    await expect(main(page)).toContainText("Theo Rivera");
    await expect(page.getByRole("img", { name: "Family tree diagram" })).toBeVisible();

    await main(page).getByRole("link", { name: /Maya Rivera/ }).first().click();
    await expect(page).toHaveURL(/#\/person\//);
    await expect(main(page).getByRole("heading", { level: 1 })).toContainText("Maya Rivera");
  });

  test("builds a report on request, and prints it without the app around it", async ({ page }) => {
    await open(page, "/report");
    // Nothing is read until asked: a report can touch every dataset in the archive.
    await expect(main(page)).toContainText("Nothing has been read yet");
    await main(page).getByRole("button", { name: "Build report" }).click();

    await expect(page.getByRole("heading", { name: "Active conditions" })).toBeVisible();
    await expect(page.getByRole("heading", { name: "Lab / test results" })).toBeVisible();
    await expect(main(page)).toContainText("Lipid panel");
    await expect(page.getByRole("heading", { name: /Measurements & vitals/ })).toBeVisible();

    // On paper it is a handout, not a screenshot of an app.
    const banner = page.getByRole("status").filter({ hasText: "Read-only copy of" });
    await expect(banner).toBeVisible();
    await page.emulateMedia({ media: "print" });
    await expect(primaryNav(page)).toBeHidden();
    // The report also holds analytics panels with their own role=status, so
    // name the banner that must not print.
    await expect(banner).toBeHidden();
    await expect(page.getByRole("heading", { name: "Active conditions" })).toBeVisible();
    await page.emulateMedia({ media: "screen" });
  });

  test("prints a report for each person, one after the other on their own pages", async ({ page }) => {
    await open(page, "/report");
    await main(page).getByRole("checkbox", { name: "Theo Rivera" }).check();
    await main(page).getByRole("button", { name: "Build report" }).click();
    const names = main(page).getByRole("heading", { level: 1, name: / Rivera$/ });
    await expect(names).toHaveText(["Maya Rivera", "Theo Rivera"]);
    const pageBreak = (person: number) => names.nth(person).evaluate((heading) => {
      let node: Element | null = heading;
      while (node && getComputedStyle(node).breakBefore === "auto") node = node.parentElement;
      return node ? getComputedStyle(node).breakBefore : "auto";
    });
    expect(await pageBreak(0)).toBe("auto");
    expect(await pageBreak(1)).toBe("page");
  });

  test("the report lists documents and prints, and a rebuilt one follows the sections", async ({ page }) => {
    const external: string[] = [];
    await page.route(/^https?:/, async (route) => {
      external.push(route.request().url());
      await route.abort();
    });
    await page.addInitScript(() => {
      const counted = window as unknown as { __prints: number };
      counted.__prints = 0;
      window.print = () => {
        counted.__prints += 1;
      };
    });
    const prints = () => page.evaluate(() => (window as unknown as { __prints: number }).__prints);
    await open(page, "/report");
    await main(page).getByRole("button", { name: "Build report" }).click();
    await expect(page.getByRole("heading", { name: "Active conditions" })).toBeVisible();

    const sections = main(page).getByRole("group", { name: "Sections" });
    await expect(sections.getByRole("checkbox", { name: "Documents" })).toBeChecked();
    const documents = main(page).getByRole("heading", { name: "Documents", exact: true });
    await expect(documents).toBeVisible();
    const print = main(page).getByRole("button", { name: "Print / Save PDF" });
    await expect(print).toHaveCount(1);
    await expect(print).toBeEnabled();
    expect(await prints()).toBe(0);
    await print.click();
    expect(await prints()).toBe(1);

    // The reader changes scope explicitly: records only, then rebuild.
    const keep = sections.getByRole("checkbox", { name: "Conditions & records" });
    for (const label of await sections.locator("label").all()) {
      const box = label.getByRole("checkbox");
      if ((await label.innerText()).trim() !== "Conditions & records" && (await box.isChecked())) {
        await box.uncheck();
      }
    }
    await expect(keep).toBeChecked();
    await expect(sections.getByRole("checkbox", { name: "Documents" })).not.toBeChecked();
    await expect(print).toHaveCount(0);
    await main(page).getByRole("button", { name: "Build report" }).click();
    await expect(main(page).getByText("Asthma").first()).toBeVisible();
    await expect(documents).toHaveCount(0);
    await expect(print).toBeEnabled();
    await print.click();
    expect(await prints()).toBe(2);

    // The archived files stay where they always were.
    await go(page, `/documents/${PDF.id}`);
    const save = page.getByRole("link", { name: new RegExp(`Save ${PDF.filename}`) });
    await expect(save).toHaveAttribute("href", PDF.file_path);
    expect(external).toEqual([]);
  });

  test("searches the whole archive from the keyboard", async ({ page }) => {
    await open(page);
    await page.keyboard.press("ControlOrMeta+k");

    const dialog = page.getByRole("dialog");
    await expect(dialog.getByText("Search this archive", { exact: true })).toBeVisible();
    // The index is built from the archive's own shards, so the field appears once they land.
    const field = dialog.getByRole("combobox", { name: "Search this archive" });
    await expect(field).toBeVisible();

    await field.fill(RECORDS[0].title);
    // The first result is the one Enter takes, so it is the one worth asserting on: the
    // record itself, above the calendar event that merely mentions it.
    const first = dialog.getByRole("option").first();
    await expect(first).toHaveAttribute("aria-selected", "true");
    await expect(first).toContainText(RECORDS[0].title);
    await field.press("Enter");

    await expect(page).toHaveURL(new RegExp(`#/history\\?record=${RECORDS[0].id}`));
    await expect(main(page)).toContainText(RECORDS[0].title);
  });

  // Dismissal returns to the launcher; a chosen result is a navigation, so its page takes
  // focus — the route heading here, the exact card when the route names one.
  test("search returns a dismissal to its launcher and a result to the route heading", async ({ page }) => {
    await open(page);
    const launcher = page.getByRole("button", { name: "Search this archive", exact: true });
    const field = page.getByRole("combobox", { name: "Search this archive" });
    await launcher.click();
    await field.fill("lakeside loop");
    await page.keyboard.press("Escape");
    await expect(page.getByRole("dialog")).toBeHidden();
    await expect(launcher).toBeFocused();
    await launcher.click();
    await field.fill("lakeside loop");
    await page.getByRole("group", { name: "Journal" }).getByRole("option").first().click();
    await expect(page).toHaveURL(/#\/journal\?date=2026-07-20$/);
    await expect(main(page).getByRole("heading", { level: 1, name: "Journal" })).toBeFocused();
  });

  test("switches theme, and follows the system when it has no instruction", async ({ page }) => {
    await open(page);
    const html = page.locator("html");
    await expect(html).not.toHaveClass(/dark/);

    // auto → light → dark: the control keeps "follow the system" reachable, so cycle to dark.
    const toggle = page.locator("header button[aria-label^='Theme:']");
    await toggle.click();
    await expect(html).not.toHaveClass(/dark/);
    await toggle.click();
    await expect(html).toHaveClass(/dark/);
  });

  test.describe("with the system asking for dark", () => {
    test.use({ colorScheme: "dark" });
    test("opens dark without being told to", async ({ page }) => {
      await open(page);
      await expect(page.locator("html")).toHaveClass(/dark/);
    });
  });

  test("says an archive is from a newer viewer rather than failing to render it", async ({
    page,
  }) => {
    const original = readFileSync(BOOT_JS, "utf8");
    try {
      writeFileSync(BOOT_JS, original.replace('"boot_protocol":1', '"boot_protocol":999'));
      await page.goto(ARCHIVE_URL);
      await expect(page.getByRole("heading")).toContainText("newer viewer");
      // And it still points at the half of the archive that needs no viewer at all.
      await expect(page.locator("body")).toContainText("data/");
    } finally {
      writeFileSync(BOOT_JS, original);
    }
  });
});

test("saved explanation citations work from file:// without fetch or network", async ({ page }) => {
  const requests: string[] = [];
  page.on("request", request => { if (/^https?:/.test(request.url())) requests.push(request.url()); });
  await page.addInitScript(() => {
    window.fetch = () => { throw new Error("Offline explanations must not fetch"); };
    XMLHttpRequest.prototype.open = () => { throw new Error("Offline explanations must not use XHR"); };
  });
  await open(page, `/record-explanations?id=${SAVED_EXPLANATION.id}`);
  await expect(page.getByRole("region", { name: "Archived originals" }).getByRole("link")).toHaveCount(4);
  await expect(page.getByText("Saved historical copy")).toBeVisible();
  await expect(page.getByText(/Model configuration was not checked/)).toBeVisible();
  await expect(page.getByText("What follow-up was recorded?")).toBeVisible();
  await expect(page.getByText("Saved with this explanation")).toBeVisible();
  await expect(page.getByRole("button", { name: /Save question|Remove saved question/ })).toHaveCount(0);
  await page.screenshot({ path: test.info().outputPath("saved-explanation-desktop.png"), fullPage: true });
  await page.locator("li").filter({ hasText: "What follow-up was recorded?" }).getByRole("button", { name: "View source 1 for Selected passage" }).click();
  await expect(page.getByRole("dialog")).toContainText("The report says follow-up is planned.");
  await expect(page.getByRole("dialog").getByRole("link", { name: "Open archived original" })).toHaveAttribute("href", `#/documents/${PDF.id}`);
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(page.getByRole("dialog")).toBeInViewport({ ratio: 1 });
  await page.screenshot({ path: test.info().outputPath("saved-evidence-mobile.png"), animations: "disabled" });
  expect(requests).toEqual([]);
});

test("a saved year-record citation keeps its year over file:// without network", async ({ page }) => {
  const external: string[] = [];
  page.on("request", request => { if (/^https?:/.test(request.url())) external.push(request.url()); });
  await page.route(/^https?:/, route => route.abort());
  const blocks = SAVED_EXPLANATION.result.sources.flatMap(source => source.blocks);
  const record = SAVED_EXPLANATION.result.sources.find(source => source.source.kind === "record")!;
  const title = record.blocks.find(block => block.field_path === "/title")!;
  const number = blocks.findIndex(block => block.id === title.id) + 1;
  await open(page, `/record-explanations?id=${SAVED_EXPLANATION.id}`);
  await page.getByText("Selected source details").click();
  await page.getByRole("button", { name: new RegExp(`^View source ${number} for `) }).first().click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("Around 2015");
  await expect(dialog).not.toContainText("Date not recorded");
  await expect(page.getByText("Date precision")).toHaveCount(0);
  await expect(page.getByText("Occurred year")).toHaveCount(0);
  expect(external).toEqual([]);
});

test("saved original links reveal and focus canonical history and regimen cards", async ({ page }) => {
  for (const [title, prefix] of [["Asthma", "record"], ["Metformin", "item"]]) {
    await open(page, `/record-explanations?id=${SAVED_EXPLANATION.id}`);
    await page.getByRole("link", { name: `Open archived original: ${title}` }).click();
    const card = page.locator(`[id^="${prefix}-"]`).filter({ hasText: title });
    await expect(card).toBeFocused();
    await expect(card).toBeInViewport();
  }
});


test.describe("comparison archive country formatting", () => {
  test.use({ locale: "en-US" });

  test("dated comparison follows the archived country on desktop and mobile without network", async ({ page }) => {
    const comparison = EXPLANATIONS.find(row => row.result.comparison);
    expect(comparison, "comparison must be shipped in the actual assembled archive").toBeTruthy();
    const requests: string[] = [];
    page.on("request", request => { if (/^https?:/.test(request.url())) requests.push(request.url()); });
    await page.addInitScript(() => {
      window.fetch = () => { throw new Error("Offline comparisons must not fetch"); };
      XMLHttpRequest.prototype.open = () => { throw new Error("Offline comparisons must not use XHR"); };
    });
    // v1 archives capture country/zone only. The GB fixture must ignore reader locale
    // and stale device preferences, including when opening either archived original.
    const earlierDate = "06/02/2026", currentDate = "06/05/2026";
    for (const [viewport, style] of [
      [{ width: 1280, height: 800 }, "mdy"],
      [{ width: 390, height: 844 }, "long"],
    ] as const) {
      await page.setViewportSize(viewport);
      await open(page, `/record-explanations?id=${comparison!.id}`);
      await page.evaluate(value => {
        localStorage.setItem("mm_date_style", value);
        localStorage.setItem("mm_time_style", "h12");
      }, style);
      await page.reload();
      await expect(page.getByRole("status")).toContainText("Read-only copy of");
      for (const heading of ["What changed", "What stayed the same", "What cannot be compared"]) {
        await expect(page.getByRole("heading", { name: heading, exact: true })).toBeVisible();
      }
      await expect(page.getByText("Not recorded in this selection", { exact: true }).first()).toBeVisible();
      await expect(page.getByText(`Lipid panel · ${earlierDate}`, { exact: true })).toBeVisible();
      await expect(page.getByText(`Lipid panel · ${currentDate}`, { exact: true })).toBeVisible();
      for (const [side, index] of [["earlier", 1], ["current", 0]] as const) {
        const source = comparison!.result.sources[index];
        const citation = page.getByRole("button", { name: new RegExp(`View ${side} source.*total_cholesterol`) });
        await citation.click();
        const dialog = page.getByRole("dialog");
        const quotation = source.blocks.find(block => block.field_path === "/results/0")!.text;
        await expect(dialog).toContainText(quotation);
        await expect(dialog).toContainText(side === "earlier" ? earlierDate : currentDate);
        await expect(dialog).toBeInViewport({ ratio: 1 });
        await expect(dialog.getByRole("link", { name: "Open archived original" })).toHaveAttribute("href", `#/labs/${source.source.id}`);
        await page.keyboard.press("Escape");
        await expect(citation).toBeFocused();
        await citation.click();
        await dialog.getByRole("link", { name: "Open archived original" }).click();
        await expect(page).toHaveURL(new RegExp(`#/labs/${source.source.id}$`));
        await expect(page.getByRole("heading", { name: "Lipid panel", exact: true })).toBeVisible();
        await page.goBack();
        await expect(page.getByRole("heading", { name: "What changed", exact: true })).toBeVisible();
      }
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    }
    expect(requests).toEqual([]);
  });
});


// Frozen cards use the same geometry contract as live cards. Mutate a COPY of the fixture
// shard and always restore its bytes; the committed viewer dist is never edited here.
test("frozen long twelve-slot regimen wraps and keeps its export-time next scheduled text", async ({page}) => {
  const dataFile = fileURLToPath(new URL("viewer/data/supplements-000.js", ARCHIVE_DIR));
  const original = readFileSync(dataFile, "utf8");
  const name = "FictionalLongUnbreakableMedicationName".repeat(4);
  const delivery = JSON.parse(original.slice(original.indexOf("push(") + 5, original.lastIndexOf(");")));
  const row = delivery[2].rows.find((s: {name: string}) => s.name === "Methotrexate");
  row.name = name;
  row.schedule.slots = Array.from({length: 12}, (_, i) => ({time: `${String(i + 8).padStart(2, "0")}:00`, label: null}));
  writeFileSync(dataFile, `${original.slice(0, original.indexOf("push(") + 5)}${JSON.stringify(delivery)});`);
  try {
    const labels: string[] = [];
    for (const year of [2035, 2040]) {
      await page.clock.setFixedTime(new Date(`${year}-01-01T12:00:00Z`));
      await open(page, "/medications");
      for (const width of [320, 390, 768, 1440]) {
        await page.setViewportSize({width, height: 1000});
        for (const dark of [false, true]) {
          await page.evaluate(on => document.documentElement.classList.toggle("dark", on), dark);
          const card = page.locator(`[id="item-${row.id}"]`);
          for (const text of [card.getByText(name, {exact: true}), card.getByText(/12 times a day/), card.getByText(/^Next scheduled at export:/)]) {
            await text.scrollIntoViewIfNeeded();
            expect(await text.evaluate(el => {
              const r = document.createRange(); r.selectNodeContents(el); const b = el.getBoundingClientRect();
              return [...r.getClientRects()].every(g => g.left >= b.left - 1 && g.right <= b.right + 1 && g.bottom <= b.bottom + 1) && el.scrollWidth <= el.clientWidth + 1;
            })).toBe(true);
          }
          labels.push(await card.getByText(/^Next scheduled at export:/).innerText());
          await expect(card.getByRole("img", {name: /of the doses expected/})).toBeAttached();
          expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
        }
      }
    }
    expect(new Set(labels).size).toBe(1);
  } finally { writeFileSync(dataFile, original); }
});

for (const mode of ["contrast", "motion"] as const) {
  test(`read-only dated regimen sheet ${mode} keeps focus and makes no network requests`, async ({page}) => {
    const dataFile = fileURLToPath(new URL("viewer/data/supplement_intakes-000.js", ARCHIVE_DIR));
    const original = readFileSync(dataFile, "utf8");
    const delivery = JSON.parse(original.slice(original.indexOf("push(") + 5, original.lastIndexOf(");")));
    const intake = delivery[2].rows[0];
    intake.dose = "2.5 mg";
    delivery[2].rows.push({...intake, id: "inspection-date-only", taken_at: null, dose: null});
    writeFileSync(dataFile, `${original.slice(0, original.indexOf("push(") + 5)}${JSON.stringify(delivery)});`);
    try {
      await page.emulateMedia(mode === "contrast" ? {forcedColors: "active", contrast: "more"} : {reducedMotion: "reduce"});
      const network: string[] = [];
      page.on("request", request => { if (/^https?:/.test(request.url())) network.push(request.url()); });
      await open(page, "/medications");
      const entry = main(page).getByRole("button", {name: /Inspect.*Metformin/}).first();
      await entry.scrollIntoViewIfNeeded(); await entry.focus();
      expect(await entry.evaluate(el => getComputedStyle(el).outlineStyle)).not.toBe("none");
      await entry.press("Enter");
      const sheet = page.getByRole("dialog", {name: "Dose history"});
      await expect(sheet).toContainText("Metformin"); await expect(sheet).toContainText(/\d of \d doses? taken|\d taken ·/);
      await expect(sheet.getByText("Time not recorded", {exact: true})).toBeVisible();
      await expect(sheet.getByText(/ · 2\.5 mg$/)).toBeVisible();
      await expect(sheet.getByRole("button", {name: /Remove|Log|Skip|Different amount/})).toHaveCount(0);
      if (mode === "motion") expect(await sheet.evaluate(el => getComputedStyle(el).animationName)).toBe("none");
      const back = sheet.getByRole("button", {name: "Go back"});
      expect((await back.boundingBox())!.height).toBeGreaterThanOrEqual(44);
      await back.click();
      await expect(entry).toBeFocused(); expect(network).toEqual([]);
      await page.screenshot({path: test.info().outputPath(`archive-history-${mode}.png`), fullPage: true});
    } finally { writeFileSync(dataFile, original); }
  });
}

// Privacy restricts live egress; a patient's offline copy still renders its saved layout.
test("restricted orphaned hub remains readable over file:// without share actions", async ({ page }) => {
  const path = fileURLToPath(new URL("viewer/data/hub_data-000.js", ARCHIVE_DIR));
  const original = readFileSync(path, "utf8");
  const prefix = original.slice(0, original.indexOf("push(") + 5);
  const delivery = JSON.parse(original.slice(prefix.length, original.lastIndexOf(");")));
  const id = delivery[2].rows[0].hub.id;
  for (const row of delivery[2].rows) {
    if (row.hub.id === id) { row.hub.inherited_private = true; row.hub.record_id = null; }
  }
  writeFileSync(path, `${prefix}${JSON.stringify(delivery)});`);
  try {
    await open(page, `/hubs/${encodeURIComponent(id)}`);
    await expect(main(page).getByText("Private-source layout")).toBeVisible();
    await expect(main(page)).toContainText("66.5 kg");
    await expect(main(page).getByRole("button", { name: /Share|Create link/ })).toHaveCount(0);
  } finally { writeFileSync(path, original); }
});

for (const kind of ["medication", "supplement"] as const) {
  test(`private ${kind} search switches person and opens stopped history offline`, async ({ page }) => {
    const keys = ["members", "supplements", "supplement_intakes"];
    const originals = keys.map(key => {
      const path = fileURLToPath(new URL(`viewer/data/${key}-000.js`, ARCHIVE_DIR));
      const text = readFileSync(path, "utf8");
      const delivery = readShardDelivery<ShardPayload>(text);
      return { key, path, text, delivery };
    });
    const members = originals[0].delivery[2].rows as {id: string; is_self: boolean; display_name: string}[];
    members.forEach(member => { member.is_self = false; });
    members[1].display_name = "Sam Rivera";
    const privateRow = { ...originals[1].delivery[2].rows[0] as object, id: "s05-private", member_id: members[1].id,
      name: "Zinnia private name", dose: 7.5, dose_unit: "mg", notes: "Zinnia private reason", kind,
      exclude_from_processing: true, active: false, started_on: "2026-09-07", ended_on: "2026-09-07" };
    originals[1].delivery[2].rows = [privateRow, { ...privateRow, id: "s05-other", member_id: members[0].id }];
    originals[2].delivery[2].rows = [{ id: "s05-intake", supplement_id: privateRow.id, member_id: members[1].id,
      taken_on: "2026-09-07", taken_at: "2026-09-07T07:00:00Z", source: "manual" }];
    const originalBoot = readFileSync(BOOT_JS, "utf8");
    const bootDelivery = readShardDelivery<BootPayload>(originalBoot);
    bootDelivery[2].manifest.created_at = "2026-09-07T12:00:00Z";
    const route = kind === "medication" ? "medications" : "supplements";
    bootDelivery[2].viewer_context!.hidden_features = [route];
    const network: string[] = [];
    page.on("request", request => { if (/^https?:/.test(request.url())) network.push(request.url()); });
    await page.addInitScript(() => {
      window.fetch = () => { throw new Error("Private archive search must not fetch"); };
      XMLHttpRequest.prototype.open = () => { throw new Error("Private archive search must not use XHR"); };
    });
    try {
      for (const {path, delivery} of originals) {
        writeFileSync(path, `window.__DMD_DELIVER__.push(${JSON.stringify(delivery)});`);
      }
      writeFileSync(BOOT_JS, `window.__DMD_DELIVER__.push(${JSON.stringify(bootDelivery)});`);
      await open(page);
      await page.getByRole("combobox", {name: "Show data for"}).selectOption(members[0].id);
      await expect(page.getByRole("combobox", {name: "Show data for"})).toHaveValue(members[0].id);
      await page.getByRole("button", {name: "Search this archive"}).click();
      await page.getByRole("combobox", {name: "Search this archive"}).fill("Zinnia private name");
      await page.getByRole("option").filter({hasText: `${kind === "medication" ? "Medication" : "Supplement"} · Sam Rivera`}).click();
      await expect(page).toHaveURL(new RegExp(`#/${route}\\?item=s05-private$`));
      await expect(page.getByRole("combobox", {name: "Show data for"})).toHaveValue(members[1].id);
      await page.getByRole("button", {name: "Show it anyway"}).click();
      const card = page.locator('[id="item-s05-private"]');
      await expect(card).toHaveAttribute("aria-current", "true");
      await expect(card).toBeFocused();
      await expect(card).toContainText("Kept private");
      await expect(card).toContainText("7.5 mg");
      await page.getByTestId("regimen-history-s05-private").getByRole("button", {name: /Inspect/}).click();
      const sheet = page.getByRole("dialog", {name: "Dose history"});
      await expect(sheet).toContainText("Zinnia private name");
      await expect(sheet).toContainText("Sam Rivera");
      await expect(sheet.getByRole("button", {name: /Remove|Log|Skip/})).toHaveCount(0);
      await sheet.getByRole("button", {name: "Go back"}).click();
      await page.getByRole("combobox", {name: "Show data for"}).selectOption(members[0].id);
      await expect(card).toHaveCount(0);
      await page.getByRole("button", {name: "Search this archive"}).click();
      await page.getByRole("combobox", {name: "Search this archive"}).fill("Zinnia private name");
      await page.getByRole("option").filter({hasText: `${kind === "medication" ? "Medication" : "Supplement"} · Sam Rivera`}).click();
      await expect(page.getByRole("combobox", {name: "Show data for"})).toHaveValue(members[1].id);
      await expect(card).toHaveAttribute("aria-current", "true");
      await expect(card).toBeFocused();
      await expect(card).toBeInViewport();
      const events = bootDelivery[2].datasets.find(entry => entry.key === "events")!;
      for (const file of events.files) {
        const text = readFileSync(fileURLToPath(new URL(`viewer/data/${file}`, ARCHIVE_DIR)), "utf8");
        const delivery = readShardDelivery<{rows: {event_type: string; supplement_id?: string | null}[]}>(text);
        expect(delivery[2].rows.every(event =>
          !event.supplement_id && !["supplement", "medication"].includes(event.event_type))).toBe(true);
      }
      expect(network).toEqual([]);
    } finally {
      for (const {path, text} of originals) writeFileSync(path, text);
      writeFileSync(BOOT_JS, originalBoot);
    }
  });
}

// Focus, targets, navigation and scrollbars, measured in a real browser over
// file:// — jsdom can prove the order of focus targets, never a hit rectangle or a scrollbar.
type Box = { x: number; y: number; width: number; height: number };
const overlaps = (a: Box, b: Box) =>
  a.x < b.x + b.width && b.x < a.x + a.width && a.y < b.y + b.height && b.y < a.y + a.height;

/** Layout is in 1/64 px units, so a 44 px box at a fractional offset can measure 43.99999. */
const LAYOUT_EPSILON = 1 / 64;

/** A real hit frame: both sides at least `min` CSS px, and a pointer at its centre reaches the
 *  control itself (Playwright's trial click: visible, stable, not covered — nothing is clicked). */
async function expectTarget(target: Locator, min: number): Promise<Box> {
  await expect(target).toBeVisible();
  await target.click({ trial: true, timeout: 5_000 });
  const box = (await target.boundingBox())!;
  expect(box.width, "target width").toBeGreaterThanOrEqual(min - LAYOUT_EPSILON);
  expect(box.height, "target height").toBeGreaterThanOrEqual(min - LAYOUT_EPSILON);
  return box;
}

const notBody = (page: Page) => page.evaluate(() => document.activeElement?.tagName);

test.describe("focus, targets and scrollbars", () => {
  for (const key of ["/", "ControlOrMeta+k"]) {
    test(`a ${key}-opened search returns its dismissal to the persistent Search button`, async ({ page }) => {
      await open(page);
      await page.keyboard.press(key);
      await expect(page.getByRole("dialog", { name: "Search this archive" })).toBeVisible();
      await page.keyboard.press("Escape");
      await expect(page.getByRole("dialog")).toBeHidden();
      await expect(page.getByRole("button", { name: "Search this archive", exact: true })).toBeFocused();
      expect(await notBody(page)).not.toBe("BODY");
    });
  }

  test("navigation and Back focus the real route heading; a hidden launcher falls back to the Overview's", async ({ page }) => {
    await open(page);
    const overview = main(page).getByRole("heading", { level: 1, name: "Rivera" });
    await expect(overview).toBeVisible();
    // The shell's "Archive" fallback exists only for a route with no heading of its own.
    await expect(page.getByRole("heading", { name: "Archive", exact: true })).toHaveCount(0);
    await primaryNav(page).getByRole("link", { name: "Journal", exact: true }).click();
    await expect(main(page).getByRole("heading", { level: 1, name: "Journal" })).toBeFocused();
    await expect(page.getByRole("heading", { name: "Archive", exact: true })).toHaveCount(0);
    await page.goBack();
    await expect(overview).toBeFocused();
    const launcher = page.getByRole("button", { name: "Search this archive", exact: true });
    await launcher.click();
    await expect(page.getByRole("dialog")).toBeVisible();
    // By CSS: the open modal hides the page from the accessibility tree, so a role query can't.
    await page.locator('header button[aria-label="Search this archive"]').evaluate((node) => {
      (node as HTMLElement).style.display = "none";
    });
    await page.keyboard.press("Escape");
    await expect(page.getByRole("dialog")).toBeHidden();
    await expect(overview).toBeFocused();
    expect(await notBody(page)).not.toBe("BODY");
  });

  test("the small-screen drawer is the one exposed navigation and survives its breakpoint", async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await open(page, "/journal");
    const menu = page.getByRole("button", { name: "Open menu", exact: true });
    const drawer = page.getByRole("dialog", { name: "Navigation" });
    const exposedNavs = page.getByRole("navigation", { name: "Primary" });
    await expect(exposedNavs).toHaveCount(0); // the sidebar is not rendered below md
    await menu.click();
    await expect(drawer).toBeVisible();
    await expect(exposedNavs).toHaveCount(1);
    await expect(drawer.getByRole("link", { name: "Journal", exact: true })).toHaveAttribute("aria-current", "page");
    await expect(drawer.locator('a[aria-current="page"]')).toHaveCount(1);
    // The drawer traps Tab: the header and the hidden sidebar behind it are unreachable.
    for (let step = 0; step < 6; step++) {
      await page.keyboard.press("Tab");
      expect(await drawer.evaluate((node) => node.contains(document.activeElement))).toBe(true);
    }
    await page.keyboard.press("Escape");
    await expect(drawer).toBeHidden();
    await expect(menu).toBeFocused();
    await menu.click();
    await drawer.getByRole("link", { name: "Medical history", exact: true }).click();
    await expect(page).toHaveURL(/#\/history$/);
    await expect(drawer).toBeHidden();
    await expect(main(page).getByRole("heading", { level: 1 })).toBeFocused();
    // Browser Back with the drawer open is a navigation: it closes the drawer and the
    // destination's heading takes focus, not Open menu.
    await menu.click();
    await expect(drawer).toBeVisible();
    await page.goBack();
    await expect(page).toHaveURL(/#\/journal$/);
    await expect(drawer).toBeHidden();
    await expect(main(page).getByRole("heading", { level: 1, name: "Journal" })).toBeFocused();
    await menu.click();
    await expect(drawer.getByRole("link", { name: "Journal", exact: true })).toHaveAttribute("aria-current", "page");
    await page.keyboard.press("Escape");
    await expect(menu).toBeFocused();
    // Open across the viewer's own breakpoint (768, not web's 1024): it closes onto the
    // sidebar's active row, and crossing back leaves it closed with focus on Open menu.
    await menu.click();
    await expect(drawer).toBeVisible();
    await page.setViewportSize({ width: 768, height: 844 });
    await expect(drawer).toBeHidden();
    await expect(menu).toBeHidden();
    const active = primaryNav(page).locator('a[aria-current="page"]');
    await expect(active).toHaveCount(1);
    await expect(active).toBeFocused();
    await page.setViewportSize({ width: 767, height: 844 });
    await expect(menu).toBeVisible();
    await expect(drawer).toBeHidden();
    await expect(exposedNavs).toHaveCount(0);
    await expect(menu).toBeFocused();
    for (const width of [1280, 390]) {
      await page.setViewportSize({ width, height: 844 });
      await expect(exposedNavs).toHaveCount(width >= 768 ? 1 : 0);
    }
  });

  for (const width of [320, 390, 430]) {
    test(`header, drawer and dialog controls keep real targets at ${width} px`, async ({ page }) => {
      await page.setViewportSize({ width, height: 800 });
      await open(page);
      const banner = page.getByRole("banner");
      const toggle = banner.getByRole("button", { name: /^Theme:/ });
      const controls = [
        banner.getByRole("button", { name: "Open menu", exact: true }),
        banner.getByRole("combobox", { name: "Show data for" }),
        banner.getByRole("button", { name: "Search this archive", exact: true }),
        banner.getByRole("link", { name: "Print report" }),
      ];
      const boxes: Box[] = [];
      for (const control of controls) boxes.push(await expectTarget(control, 44));
      // The theme button, measured in every state (auto → light → dark → auto): its frame is on
      // the button itself, the icon stays visible and it never sits over a neighbour.
      const states = ["Theme: follow the system", "Theme: light", "Theme: dark", "Theme: follow the system"];
      for (const [index, label] of states.entries()) {
        await expect(toggle).toHaveAccessibleName(label);
        const box = await expectTarget(toggle, 44);
        await expect(toggle.locator("svg")).toBeVisible();
        for (const neighbour of boxes) expect(overlaps(box, neighbour)).toBe(false);
        if (index < states.length - 1) await toggle.click();
      }
      for (const [i, a] of boxes.entries()) for (const b of boxes.slice(i + 1)) expect(overlaps(a, b)).toBe(false);
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);

      await banner.getByRole("button", { name: "Open menu", exact: true }).click();
      const drawer = page.getByRole("dialog", { name: "Navigation" });
      await expectTarget(drawer.getByRole("button", { name: "Close menu" }), 44);
      for (const link of (await drawer.getByRole("navigation").getByRole("link").all()).slice(0, 8)) {
        await link.scrollIntoViewIfNeeded();
        await expectTarget(link, 24);
      }
      await page.keyboard.press("Escape");
      await expect(drawer).toBeHidden();

      await banner.getByRole("button", { name: "Search this archive", exact: true }).click();
      const dialog = page.getByRole("dialog", { name: "Search this archive" });
      const close = await expectTarget(dialog.getByRole("button", { name: "Close", exact: true }), 44);
      const title = (await dialog.getByRole("heading", { name: "Search this archive" }).boundingBox())!;
      expect(overlaps(close, title)).toBe(false);
      await page.keyboard.press("Escape");
      await expect(banner.getByRole("button", { name: "Search this archive", exact: true })).toBeFocused();
    });
  }

  test("denied storage still themes, keeps focus and paints dark scrollbars, with no network", async ({ page }) => {
    const network: string[] = [];
    await page.route(/^https?:\/\//, (route) => { network.push(route.request().url()); return route.abort(); });
    page.on("request", (request) => { if (/^https?:/.test(request.url())) network.push(request.url()); });
    // Before any page script: `localStorage` itself throws, as a locked-down file:// page can.
    await page.addInitScript(() => {
      Object.defineProperty(window, "localStorage", {
        configurable: true,
        get() { throw new DOMException("Storage is denied", "SecurityError"); },
      });
    });
    await page.setViewportSize({ width: 1280, height: 420 });
    await open(page);
    const toggle = page.getByRole("banner").getByRole("button", { name: /^Theme:/ });
    await toggle.focus();
    await page.keyboard.press("Enter"); // auto → light
    await expect(page.locator("html")).not.toHaveClass(/dark/);
    await page.keyboard.press("Enter"); // light → dark
    await expect(page.locator("html")).toHaveClass(/dark/);
    await expect(toggle).toHaveAccessibleName("Theme: dark");
    await expect(toggle).toBeFocused();
    const surface = page.locator(".dmd-scroll-surface:visible").first();
    const styles = await surface.evaluate((node) => {
      const css = getComputedStyle(node);
      return { scheme: css.colorScheme, colors: css.scrollbarColor, overflow: node.scrollHeight > node.clientHeight };
    });
    expect(styles.overflow).toBe(true);
    expect(styles.scheme).toBe("dark");
    expect(styles.colors).not.toBe("auto");
    await page.emulateMedia({ forcedColors: "active" });
    await expect.poll(() => surface.evaluate((node) => getComputedStyle(node).scrollbarColor)).toBe("auto");
    await page.screenshot({ path: test.info().outputPath("forced-colors-dark-sidebar.png") });
    expect(network).toEqual([]);
  });
});

// Record ↔ document navigation and the condition filter, entirely from the
// assembled archive's own shards, over file://, with no request leaving the folder.
test("walks record → study → record → file and filters by condition, offline", async ({ page }) => {
  const network: string[] = [];
  page.on("request", (request) => { if (/^https?:/.test(request.url())) network.push(request.url()); });
  const asthma = RECORDS.find((r) => r.title === "Asthma")!;
  const study = COLLECTIONS[0];
  const members = fixture<{ id: string; display_name: string }[]>("members");
  const rows = fixture<(Doc & { scan_status: string })[]>("documents");
  const pending = rows.find((d) => d.scan_status === "pending")!;
  const blocked = rows.find((d) => d.scan_status === "blocked")!;
  const picker = () => page.getByRole("combobox", { name: "Show data for" });

  // History: the Asthma card lists its study once (not the study's directly-linked slice).
  await open(page, "/history");
  const linked = page.locator(`#record-${asthma.id}`).getByRole("list", { name: "Documents linked to Asthma" });
  await expect(linked.getByRole("link", { name: study.name })).toBeVisible();
  await expect(linked.getByRole("link", { name: DICOM.filename })).toHaveCount(0);
  await linked.getByRole("link", { name: study.name }).click();
  await expect(main(page).getByRole("heading", { level: 1 })).toHaveText(study.name);

  // The study names its record and opens THAT person's card, focused, with the picker on
  // someone else and left there.
  await picker().selectOption(members[1].id);
  await main(page).getByRole("link", { name: `Asthma · ${members[0].display_name}` }).click();
  await expect(page).toHaveURL(new RegExp(`#/history\\?member=${members[0].id}&record=${asthma.id}$`));
  await expect(page.locator(`#record-${asthma.id}`)).toBeFocused();
  await expect(picker()).toHaveValue(members[1].id);

  // …and a linked safe file opens at its own archive path.
  await page.locator(`#record-${asthma.id}`).getByRole("link", { name: PDF.filename }).click();
  await expect(page.getByRole("link", { name: new RegExp(`Save ${PDF.filename}`) })).toHaveAttribute("href", PDF.file_path);

  // A pending or removed file has no downloadable target and no preview.
  for (const row of [pending, blocked]) {
    await go(page, `/documents/${row.id}`);
    await expect(main(page).getByRole("heading", { level: 1 })).toHaveText(row.filename);
    await expect(main(page).locator("a[download], embed, iframe, img")).toHaveCount(0);
  }

  // The filter: everyone's chips name their person; one person's don't.
  await picker().selectOption({ label: "Everyone" });
  await go(page, "/documents");
  const chips = main(page).getByRole("group", { name: "Filter by condition" }).getByRole("button");
  await expect(chips).toHaveText(["All", `Asthma · ${members[0].display_name}`, `Eczema · ${members[1].display_name}`]);
  await picker().selectOption(members[0].id);
  await expect(chips).toHaveText(["All", "Asthma"]);
  await chips.filter({ hasText: /^Asthma$/ }).click();
  await expect(main(page).getByRole("link", { name: new RegExp(study.name) })).toBeVisible();
  await expect(main(page).getByRole("link", { name: new RegExp(pending.filename) })).toHaveCount(0);
  expect(network).toEqual([]);
});

// A copied archive can lose a file. The page says so; it never says there was nothing in it.
test("a missing data file is reported as unreadable, not as an empty record", async ({ page, problems }) => {
  const boot = readFileSync(BOOT_JS, "utf8");
  const datasets: { key: string; files: string[] }[] = JSON.parse(
    boot.slice(boot.indexOf("push(") + 5, boot.lastIndexOf(");")),
  )[2].datasets;
  const removed = datasets
    .filter(({ key }) => key === "members" || key === "genetic_variants")
    .flatMap(({ files }) => files)
    .map((name) => {
      const path = fileURLToPath(new URL(`viewer/data/${name}`, ARCHIVE_DIR));
      return { path, bytes: readFileSync(path) };
    });
  expect(removed).toHaveLength(2);
  try {
    for (const { path } of removed) unlinkSync(path);
    await open(page, "/people");
    await expect(main(page)).toContainText("Couldn’t read part of this archive");
    await expect(main(page)).not.toContainText("This archive lists no people");
    await go(page, "/genetics");
    await expect(main(page).getByRole("heading", { level: 1 })).toContainText("Genetics");
    await expect(main(page)).toContainText("Couldn’t read part of this archive");
    await expect(main(page)).not.toContainText("No genetic variants in this archive");
  } finally {
    for (const { path, bytes } of removed) writeFileSync(path, bytes);
  }
  // The browser itself logs each file it can't find. Anything else is still a problem.
  const others = problems.filter((problem) => !problem.includes("ERR_FILE_NOT_FOUND"));
  problems.splice(0, problems.length, ...others);
});

// Family history pinned to a subject, a relative opened in that context, Back after a
// reload — over file://, with the emitted onset and zero network requests.
test("family history keeps its subject through a relative, a reload and Back", async ({ page }) => {
  const [maya, theo] = fixture<{ id: string; display_name: string }[]>("members");
  const requests: string[] = [];
  page.on("request", (request) => { if (/^https?:/.test(request.url())) requests.push(request.url()); });
  await open(page, `/family-history?member=${theo.id}`);
  const row = main(page).getByRole("link", { name: /Asthma/ });
  await expect(row).toContainText("Onset around age 42");
  await row.click();
  await expect(page).toHaveURL(new RegExp(`#/person/${maya.id}\\?historySubject=${theo.id}$`));
  await page.reload();
  await expect(page.getByRole("status")).toContainText("Read-only copy of");
  const back = main(page).getByRole("link", { name: `Back to ${theo.display_name}'s family history` });
  await expect(back).toBeVisible();
  await expect(main(page)).toContainText("Onset around age 42");
  await back.click();
  await expect(page).toHaveURL(new RegExp(`#/family-history\\?member=${theo.id}$`));
  await expect(main(page)).not.toContainText(/\(you\)/);
  expect(requests).toEqual([]);
});
