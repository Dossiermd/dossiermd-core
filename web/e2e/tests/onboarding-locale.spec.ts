import { expect, test, type Locator, type Page, type Request, type TestInfo } from "@playwright/test";
import { quickAdd, registerFreshUser, signIn } from "./helpers";

// One fictional account per serial file/project, including the en-US check.
// Locale emulation does NOT change the OS keyboard. Real EU keyboard/IME and any
// unavailable system clipboard require an owner device run.
test.describe.configure({ mode: "serial" });
let page: Page;
let memberId: string;
const hint = "Use a dot or comma for decimals. Don't use thousands separators.";
const isMeasurementWrite = (r: Request) => ["POST", "PATCH"].includes(r.method()) && /\/measurements(?:\/[^/]+)?$/.test(new URL(r.url()).pathname);

test.beforeAll(async ({ browser, playwright }, info) => {
  const request = await playwright.request.newContext();
  try {
    const user = await registerFreshUser(request, "E2E Decimal", false);
    memberId = user.selfMemberId;
    const { baseURL, locale, timezoneId } = info.project.use;
    page = await browser.newPage({ baseURL, locale, timezoneId });
    // No field-event collectors exist during registration or sign-in.
    await signIn(page, user, { onboarding: true });
  } finally {
    await request.dispose();
  }
});
test.afterAll(async () => { await page?.context().close(); });

type FieldEvent = { type: string; inputType: string | null; isComposing: boolean; value: string };
type CapturedInput = HTMLInputElement & { decimalEvidence?: { events: FieldEvent[]; listener: EventListener; types: string[] } };
async function startEvents(input: Locator) {
  await input.evaluate((element) => {
    const field = element as CapturedInput;
    const events: FieldEvent[] = [];
    const listener = (event: Event) => {
      events.push({ type: event.type, inputType: event instanceof InputEvent ? event.inputType : null,
        isComposing: event instanceof InputEvent || event instanceof KeyboardEvent ? event.isComposing : event.type.startsWith("composition"), value: field.value });
    };
    const types = ["keydown", "beforeinput", "input", "paste", "compositionstart", "compositionupdate", "compositionend"];
    types.forEach((type) => field.addEventListener(type, listener));
    field.decimalEvidence = { events, listener, types };
  });
}
async function stopEvents(input: Locator, info: TestInfo, name: string) {
  const events = await input.evaluate((element) => {
    const field = element as CapturedInput;
    const capture = field.decimalEvidence!;
    capture.types.forEach((type) => field.removeEventListener(type, capture.listener));
    delete field.decimalEvidence;
    return capture.events;
  });
  await info.attach(name, { body: JSON.stringify(events), contentType: "application/json" });
  return events;
}
async function typeDecimal(input: Locator, info: TestInfo, name: string, raw = "6,2") {
  await input.press("ControlOrMeta+A");
  await input.press("Backspace");
  await startEvents(input);
  try {
    await input.pressSequentially(raw);
    await input.press("Tab");
    await expect(input).toHaveValue(raw);
  } finally {
    await stopEvents(input, info, name);
  }
}
async function invalidNeverWrites(targetPage: Page, dialog: Locator, input: Locator, predicate: (r: Request) => boolean, saveLabel: string) {
  const writes: Request[] = [];
  const listener = (r: Request) => { if (predicate(r)) writes.push(r); };
  targetPage.on("request", listener);
  try {
    for (const raw of ["1,234,567", "1.234,5", "1,234.5", "1e3"]) {
      await input.fill(raw); // Invalid injection only; never labelled keyboard/paste evidence.
      await input.press("Tab");
      await expect(input).toHaveValue(raw);
      const save = dialog.getByRole("button", { name: saveLabel, exact: true });
      if (await save.isEnabled()) await save.click();
      await expect(input).toHaveAttribute("aria-invalid", "true");
      expect(writes).toHaveLength(0);
    }
  } finally {
    targetPage.off("request", listener);
  }
}
async function openMeasurement(targetPage = page) {
  await quickAdd(targetPage, "Log a reading");
  const dialog = targetPage.getByRole("dialog", { name: "Record a measurement" });
  await dialog.getByLabel("Measurement", { exact: true }).selectOption("blood_glucose");
  await expect(dialog.getByLabel("Unit", { exact: true })).toHaveValue("mmol/L");
  return dialog;
}
async function saveMeasurement(dialog: Locator, method: "POST" | "PATCH", value: number, targetPage = page) {
  const response = targetPage.waitForResponse((r) => isMeasurementWrite(r.request()) && r.request().method() === method);
  await dialog.getByRole("button", { name: "Save", exact: true }).click();
  const saved = await response;
  expect(saved.ok()).toBe(true);
  const body = saved.request().postDataJSON();
  expect(typeof body.value).toBe("number");
  expect(body.value).toBe(value);
  expect(body.unit).toBe("mmol/L");
  return saved.json() as Promise<{ id: string }>;
}

test("wizard preserves comma text and sends one numeric reading", async ({}, info) => {
  const wizard = page.getByRole("main");
  // Units are required: until one is chosen there is no way on, and none out.
  await expect(wizard.getByRole("button", { name: "Get started", exact: true })).toBeDisabled();
  await expect(page.getByRole("button", { name: "Finish later" })).toHaveCount(0);
  await wizard.getByRole("radio", { name: /^Metric/ }).click();
  await wizard.getByRole("button", { name: "Get started", exact: true }).click();
  // The solo seat omits the member step; navigate actual steps rather than assume an index.
  for (let step = 0; step < 5 && !(await wizard.getByLabel("Metric", { exact: true }).count()); step++) {
    await wizard.getByRole("button", { name: /^(Skip step|Next)$/ }).click();
  }
  await wizard.getByLabel("Metric", { exact: true }).selectOption("blood_glucose");
  const input = wizard.getByRole("textbox", { name: "Value (mmol/L)", exact: true });
  await invalidNeverWrites(page, wizard, input, isMeasurementWrite, "Save");
  await typeDecimal(input, info, "wizard-keys");
  await saveMeasurement(wizard, "POST", 6.2);
  await page.getByRole("button", { name: "Finish later" }).click();
  await expect(page.getByRole("button", { name: "Quick add" })).toBeVisible();
});

test("measurement add/edit retains synthetic composition, blocks malformed text and reopens unchanged", async ({}, info) => {
  const dialog = await openMeasurement();
  const input = dialog.getByRole("textbox", { name: "Value", exact: true });
  await typeDecimal(input, info, "measurement-keys");
  await expect(dialog.getByText(hint, { exact: true })).toHaveCount(1);
  await expect(input).toHaveAttribute("aria-describedby", /\S/);
  await input.press("ControlOrMeta+A"); await input.press("Backspace");
  await startEvents(input);
  try {
    // Supplementary synthetic IME sequence, not a claim of real OS IME input.
    await input.dispatchEvent("compositionstart", { data: "" });
    await input.dispatchEvent("compositionupdate", { data: "6," });
    await input.evaluate((node) => {
      const field = node as HTMLInputElement;
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(field, "6,2");
      field.dispatchEvent(new InputEvent("input", { bubbles: true, inputType: "insertCompositionText", data: "6,2", isComposing: true }));
    });
    await input.dispatchEvent("compositionend", { data: "6,2" });
    await input.press("Tab"); await expect(input).toHaveValue("6,2");
  } finally { await stopEvents(input, info, "measurement-synthetic-composition"); }
  await invalidNeverWrites(page, dialog, input, isMeasurementWrite, "Save");
  await typeDecimal(input, info, "measurement-corrected-keys");
  await saveMeasurement(dialog, "POST", 6.2);
  await page.goto(`/measurements/table?member=${memberId}`);
  await page.getByRole("button", { name: "Edit", exact: true }).first().click();
  const edit = page.getByRole("dialog", { name: "Edit reading" });
  const editedInput = edit.getByRole("textbox", { name: "Value", exact: true });
  await expect(editedInput).toHaveValue("6.2");
  await invalidNeverWrites(page, edit, editedInput, isMeasurementWrite, "Save");
  await typeDecimal(editedInput, info, "measurement-edit-keys", "6.2");
  await saveMeasurement(edit, "PATCH", 6.2);
  await page.getByRole("button", { name: "Edit", exact: true }).first().click();
  await expect(edit.getByRole("textbox", { name: "Value", exact: true })).toHaveValue("6.2");
  await saveMeasurement(edit, "PATCH", 6.2);
});

test("custom food comma quantity reaches the real diary body", async ({}, info) => {
  await page.goto(`/nutrition?member=${memberId}`);
  await page.getByRole("button", { name: "Add food", exact: true }).first().click();
  const dialog = page.getByRole("dialog");
  await dialog.getByRole("tab", { name: "Custom", exact: true }).click();
  await dialog.getByLabel("Food name", { exact: true }).fill("Synthetic oats");
  await dialog.getByLabel("Serving unit", { exact: true }).fill("g");
  const input = dialog.getByRole("textbox", { name: "Number of servings eaten", exact: true });
  const isFood = (r: Request) => r.method() === "POST" && /\/food-entries$/.test(new URL(r.url()).pathname);
  await invalidNeverWrites(page, dialog, input, isFood, "Add to diary");
  await typeDecimal(input, info, "food-keys");
  const response = page.waitForResponse((r) => isFood(r.request()));
  await dialog.getByRole("button", { name: "Add to diary", exact: true }).click();
  const saved = await response;
  expect(saved.ok()).toBe(true);
  expect(saved.request().postDataJSON()).toMatchObject({ quantity: 6.2, serving_unit: "g" });
});

test("system clipboard paste retains comma text when engine permissions allow it", async ({ browserName }, info) => {
  test.skip(browserName === "webkit", "Manual WebKit OS clipboard acceptance required; fill is not paste.");
  const dialog = await openMeasurement();
  const input = dialog.getByRole("textbox", { name: "Value", exact: true });
  await input.click();
  if (browserName === "chromium") await page.context().grantPermissions(["clipboard-read", "clipboard-write"]);
  const available = await page.evaluate(async () => {
    try { await navigator.clipboard.writeText("6,2"); return true; } catch { return false; }
  });
  if (!available) {
    await page.keyboard.press("Escape");
    test.skip(true, "Engine denied system clipboard; manual OS clipboard run required.");
  }
  await input.press("ControlOrMeta+A"); await input.press("Backspace");
  await startEvents(input);
  let events: FieldEvent[] = [];
  try {
    await input.press("ControlOrMeta+V");
    await expect(input).toHaveValue("6,2");
  } finally { events = await stopEvents(input, info, "measurement-system-paste"); }
  expect(events.some((e) => e.type === "paste")).toBe(true);
  expect(events.some((e) => e.type === "input" && e.inputType === "insertFromPaste")).toBe(true);
  await saveMeasurement(dialog, "POST", 6.2);
});

test("en-US keeps the same comma grammar", async ({ browser }, info) => {
  const context = await browser.newContext({ baseURL: info.project.use.baseURL, locale: "en-US",
    timezoneId: "Europe/Berlin", storageState: await page.context().storageState() }); // in memory only
  const us = await context.newPage();
  try {
    await us.goto("/");
    const dialog = await openMeasurement(us);
    const input = dialog.getByRole("textbox", { name: "Value", exact: true });
    await invalidNeverWrites(us, dialog, input, isMeasurementWrite, "Save");
    await typeDecimal(input, info, "en-US-keys");
    await saveMeasurement(dialog, "POST", 6.2, us);
  } finally { await context.close(); }
});
