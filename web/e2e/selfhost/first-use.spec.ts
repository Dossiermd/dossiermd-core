import { mkdirSync, readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { expect, test, type APIRequestContext, type Locator, type Page } from "@playwright/test";

// The mail catcher the test stack sends through (web/e2e/compose.selfhost.ci.yml).
const MAILPIT = process.env.E2E_MAILPIT_URL ?? "http://127.0.0.1:8025";
// One picture per step, kept by the workflow so a person can look through the first run.
const SCREENSHOTS = fileURLToPath(new URL(`../screenshots/${process.env.E2E_SETUP ?? "local"}/`, import.meta.url));

// Browser console errors that belong to a healthy first use, each with its reason.
const EXPECTED_CONSOLE_ERRORS = [
  // A signed-out page asks whether this browser still has a session: it has not.
  /status of 401 .*\/api\/auth\/refresh\)$/,
  // "Send that again with fresher proof": the app seals a new grant or asks for the password, then repeats.
  /status of 428 /,
];

/** The newest message to `to`, once it holds what `pattern` captures. */
async function mailed(request: APIRequestContext, to: string, pattern: RegExp): Promise<string> {
  let found: string | undefined;
  await expect(async () => {
    const list = await request.get(`${MAILPIT}/api/v1/search?query=${encodeURIComponent(`to:${to}`)}`);
    expect(list.status()).toBe(200);
    const [message] = (await list.json()).messages as { ID: string }[];
    expect(message, `no mail to ${to} yet`).toBeDefined();
    const body = await request.get(`${MAILPIT}/api/v1/message/${message.ID}`);
    found = pattern.exec((await body.json()).Text)?.[1];
    expect(found, `${pattern} in the mail`).toBeDefined();
  }).toPass({ timeout: 30_000 });
  return found!;
}

/** A one-page PDF that says `text`. */
function pdf(text: string): Buffer {
  const content = `BT /F1 36 Tf 72 700 Td (${text}) Tj ET`;
  const objects = [
    "<</Type/Catalog/Pages 2 0 R>>",
    "<</Type/Pages/Kids[3 0 R]/Count 1>>",
    "<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]/Contents 4 0 R/Resources<</Font<</F1 5 0 R>>>>>>",
    `<</Length ${content.length}>>\nstream\n${content}\nendstream`,
    "<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>",
  ];
  let file = "%PDF-1.4\n";
  const offsets = objects.map((object, i) => {
    const at = file.length;
    file += `${i + 1} 0 obj\n${object}\nendobj\n`;
    return at;
  });
  const xref = file.length;
  file += `xref\n0 ${objects.length + 1}\n0000000000 65535 f \n`;
  file += offsets.map((at) => `${String(at).padStart(10, "0")} 00000 n \n`).join("");
  file += `trailer\n<</Size ${objects.length + 1}/Root 1 0 R>>\nstartxref\n${xref}\n%%EOF\n`;
  return Buffer.from(file, "latin1");
}

/**
 * Runs the journey one named step at a time. After each step the page must be healthy: no crash,
 * no error in the browser console, no failed API answer, no error message on screen, and no dialog
 * the step did not deal with itself. Then the screen is kept as a picture.
 */
function journey(page: Page) {
  const problems: string[] = [];
  page.on("pageerror", (error) => problems.push(`page crash: ${error.message}`));
  page.on("console", (message) => {
    const line = `${message.text()} (${message.location().url})`;
    if (message.type() === "error" && !EXPECTED_CONSOLE_ERRORS.some((expected) => expected.test(line))) problems.push(`console: ${line}`);
  });
  page.on("dialog", (dialog) => {
    problems.push(`browser dialog: ${dialog.message()}`);
    void dialog.dismiss();
  });
  let count = 0;
  mkdirSync(SCREENSHOTS, { recursive: true });
  return async (name: string, run: () => Promise<void>, secret?: Locator) => {
    await test.step(name, async () => {
      try {
        await run();
        await expect(page.getByRole("dialog").or(page.getByRole("alertdialog")), "an unexpected dialog").toHaveCount(0);
        await expect(page.locator('[data-sonner-toast][data-type="error"]'), "an error message").toHaveCount(0);
        expect(problems, "problems in the browser").toEqual([]);
      } catch (error) {
        // A crash shows up as a control that never appears: say what the browser said as well.
        if (error instanceof Error && problems.length > 0) error.message += `\n\nThe browser reported:\n${problems.join("\n")}`;
        throw error;
      } finally {
        count += 1;
        const file = `${String(count).padStart(2, "0")}-${name.toLowerCase().replace(/[^a-z0-9]+/g, "-")}.png`;
        await page.screenshot({ path: `${SCREENSHOTS}${file}`, fullPage: true, mask: secret ? [secret] : [] });
      }
    });
  };
}

/**
 * A new person's first use of a fresh production install, the way they do it: sign up, prove the
 * address, answer setup, take the first steps it suggests, open what they uploaded, take their data away, and sign out
 * and in again. The parts have their own tests; this one is the only run through the finished app.
 */
test("a new person signs up, sets up, opens their files, downloads an archive and signs in again", async ({ page, request }) => {
  test.setTimeout(420_000);
  const stamp = `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
  const email = `selfhost-${stamp}@example.com`;
  const invited = `partner-${stamp}@example.com`;
  const password = `Selfhost-${stamp}-Horse!9`;
  const step = journey(page);
  const button = (name: string) => page.getByRole("button", { name, exact: true });
  const heading = (name: string) => page.getByRole("heading", { name, exact: true });
  /** "Confirm it's you", which stands in front of anything that hands records out. */
  const confirmPassword = async () => {
    const prompt = page.getByRole("dialog", { name: "Confirm it's you" });
    await prompt.getByLabel("Current password").fill(password);
    await prompt.getByRole("button", { name: "Confirm", exact: true }).click();
    await expect(prompt).toBeHidden();
  };

  await step("Create account", async () => {
    await page.goto("/register");
    await page.getByLabel("Your name").fill("Sam Selfhost");
    await page.getByLabel("What should we call your space?").fill("Selfhost family");
    await page.getByLabel("Email", { exact: true }).fill(email);
    await page.getByLabel("Password", { exact: true }).fill(password);
    // The consent boxes render once the account terms load: wait for them, never snapshot an empty list.
    const consent = page.getByRole("group", { name: "Before creating your account" }).getByRole("checkbox");
    await expect(consent).toHaveCount(3);
    for (const box of await consent.all()) await box.check();
    await button("Create account").click();
    // A server nobody has vouched for: the person is asked once whether they trust it.
    await page.getByRole("dialog", { name: "Verify server security keys" })
      .getByRole("button", { name: "Trust this server" }).click();
    await expect(page.getByRole("textbox", { name: "6-digit code" })).toBeVisible();
  });

  await step("Verify email", async () => {
    await page.getByRole("textbox", { name: "6-digit code" }).fill(await mailed(request, email, /\b(\d{6})\b/));
    await button("Continue").click();
    await expect(heading("One last thing")).toBeVisible();
  }, page.getByRole("list"));

  await step("Save the recovery phrase", async () => {
    await page.getByRole("checkbox", { name: /saved my recovery phrase/ }).check();
    await button("Continue to DossierMD").click();
    const disclaimer = page.getByRole("dialog", { name: "Before you start" });
    await disclaimer.getByRole("checkbox", { name: /does not provide medical advice/ }).check();
    await disclaimer.getByRole("button", { name: "I understand — continue" }).click();
    await expect(page.getByRole("heading", { name: /^Welcome/ })).toBeVisible();
  }, page.getByRole("list"));

  await step("Setup units", async () => {
    await page.getByText("Metric", { exact: true }).click();
    await button("Continue").click();
    await expect(heading("About you")).toBeVisible();
  });

  await step("Setup about you", async () => {
    await page.getByLabel("Birth year").fill("1985");
    await page.getByLabel("Sex").selectOption("female");
    await button("Continue").click();
    await expect(heading("What brings you here?")).toBeVisible();
  });

  await step("Setup goals", async () => {
    for (const goal of ["Manage a condition", "Track my family", "Store documents", "Track everyday health"]) {
      await page.getByText(goal, { exact: true }).click();
    }
    await button("Open DossierMD").click();
    await expect(heading("Good first steps")).toBeVisible();
  });

  await step("Add a family member", async () => {
    await page.getByRole("button", { name: /^Add a family member/ }).click();
    const dialog = page.getByRole("dialog");
    await dialog.getByLabel("Name", { exact: true }).fill("Jamie Selfhost");
    await dialog.getByLabel("Relationship", { exact: true }).selectOption({ label: "Father" });
    await dialog.getByLabel("Of", { exact: true }).selectOption({ label: "Sam Selfhost (you)" });
    await dialog.getByRole("tab", { name: "Unknown" }).click();
    await dialog.getByRole("checkbox", { name: /about another person/ }).check();
    await dialog.getByRole("button", { name: "Add person", exact: true }).click();
    await expect(page.getByRole("button", { name: /^Add a family member/ })).toHaveCount(0);
  });

  await step("Log a reading", async () => {
    await page.getByRole("button", { name: /^Log a reading.*glucose/ }).click();
    const dialog = page.getByRole("dialog", { name: "Record a measurement" });
    await dialog.getByRole("button", { name: "All measurements", exact: true }).click();
    await dialog.getByRole("combobox", { name: "Search measurements", exact: true }).fill("Weight");
    await dialog.getByRole("option", { name: "Weight" }).first().click();
    await dialog.getByRole("textbox", { name: "Value", exact: true }).fill("70");
    await dialog.getByRole("button", { name: "Save", exact: true }).click();
    await expect(page.getByRole("button", { name: /^Log a reading.*glucose/ })).toHaveCount(0);
  });

  const upload = async (file: { name: string; mimeType: string; buffer: Buffer }) => {
    const dialog = page.getByRole("dialog", { name: "Upload a document" });
    await dialog.getByLabel("File", { exact: true }).setInputFiles(file);
    await dialog.getByRole("button", { name: "Upload", exact: true }).click();
    await expect(dialog).toBeHidden();
  };

  await step("Upload a document", async () => {
    await page.getByRole("button", { name: /^Upload a document/ }).click();
    await upload({ name: "clinic-letter.pdf", mimeType: "application/pdf", buffer: pdf("Clinic letter") });
    await expect(page.getByRole("button", { name: /^Upload a document/ })).toHaveCount(0);
  });

  await step("Upload another document", async () => {
    await page.getByRole("button", { name: "Quick add" }).click();
    await page.getByRole("menuitem", { name: "Upload a document" }).click();
    await upload({ name: "notes.txt", mimeType: "text/plain", buffer: Buffer.from("Take the blue tablets with food.") });
  });

  await step("Invite someone", async () => {
    await page.goto("/users");
    await button("Invite user").click();
    const dialog = page.getByRole("dialog", { name: "Invite a user" });
    await dialog.getByLabel("Name", { exact: true }).fill("Alex Selfhost");
    await dialog.getByLabel("Email", { exact: true }).fill(invited);
    await dialog.getByRole("button", { name: "Create invite", exact: true }).click();
    await confirmPassword();
    await page.getByRole("button", { name: "Done", exact: true }).click();
  });

  // Where uploads are scanned, a file opens only after the worker has checked it.
  await step("Open the uploaded PDF", async () => {
    await page.goto("/documents");
    await page.getByRole("link", { name: /clinic-letter\.pdf/ }).first().click();
    const drawn = page.getByRole("img", { name: "Page 1 of 1" });
    await expect(drawn).toBeVisible({ timeout: 90_000 });
    // Real letters on the page: a blank page is a failure too.
    await expect.poll(() => drawn.evaluate((element) => {
      const canvas = element as HTMLCanvasElement;
      const pixels = canvas.width ? canvas.getContext("2d")!.getImageData(0, 0, canvas.width, canvas.height).data : [];
      let dark = 0;
      for (let i = 0; i < pixels.length; i += 4) if (pixels[i + 3] > 0 && pixels[i] < 100) dark++;
      return dark;
    })).toBeGreaterThan(20);
  });

  await step("Open the uploaded text file", async () => {
    await page.goto("/documents");
    // The worker reads both uploads with the keys they left for it, one after the other.
    await expect(page.getByText(/· Parsed$/).nth(1)).toBeVisible({ timeout: 90_000 });
    await page.getByRole("link", { name: /notes\.txt/ }).first().click();
    await expect(page.getByText("Take the blue tablets with food.")).toBeVisible({ timeout: 90_000 });
  });

  await step("Download an archive", async () => {
    await page.goto("/your-data");
    await page.getByRole("checkbox", { name: /not encrypted/ }).check();
    const download = page.waitForEvent("download");
    await button("Download my archive").click();
    await confirmPassword();
    const archive = readFileSync(await (await download).path()).toString("latin1");
    expect(archive.startsWith("PK"), "a ZIP file").toBe(true);
    expect(archive).toContain(".pdf");
  });

  // Built by the worker with the key service's worker credential, on every setup.
  await step("Prepare an archive in the background", async () => {
    await page.getByRole("button", { name: /Prepare it in the background/ }).click();
    await button("Prepare archive").click();
    const ready = button("Download");
    await expect(ready).toBeVisible({ timeout: 90_000 });
    const download = page.waitForEvent("download");
    await ready.click();
    expect(readFileSync(await (await download).path()).toString("latin1").startsWith("PK"), "a ZIP file").toBe(true);
  });

  await step("Sign out", async () => {
    await page.getByRole("button", { name: "Switch person and account menu" }).click();
    await page.getByRole("menuitem", { name: "Sign out" }).click();
    await expect(button("Sign in")).toBeVisible();
  });

  await step("Sign in again", async () => {
    await page.goto("/login");
    await page.getByLabel("Email", { exact: true }).fill(email);
    await page.getByLabel("Password", { exact: true }).fill(password);
    await button("Sign in").click();
    await page.getByRole("link", { name: /Documents/ }).first().click();
    await expect(page.getByRole("link", { name: /clinic-letter\.pdf/ }).first()).toBeVisible();
  });

  await step("Open the emailed invitation", async () => {
    await page.context().clearCookies();
    await page.goto(await mailed(request, invited, /(https:\/\/\S+\/accept-invite\S*)/));
    await expect(page.getByText(/Selfhost family/).first()).toBeVisible();
  });
});
