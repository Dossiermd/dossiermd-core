import { expect, test, type Locator, type Page } from "@playwright/test";
import { expectTarget } from "./accessibility-assertions";

/**
 * The operator console is a consumer of the shared accessibility stylesheet
 * (`shared/src/styles/accessibility.css`) with its own local kit. Against the BUILT admin
 * preview, with a separate fictional operator (`E2E_ADMIN_EMAIL`/`E2E_ADMIN_PASSWORD`/`E2E_ADMIN_ENROLLMENT_CODE`, set by
 * `.github/scripts/web-browser-gate.sh`), in its own browser context: no patient token, no
 * patient record read.
 */
const ADMIN_URL = process.env.E2E_ADMIN_URL ?? "http://localhost:7402";
const SCHEME = {
  dark: "rgb(184, 171, 155) rgb(33, 27, 22)",
  light: "rgb(116, 107, 96) rgb(243, 239, 231)",
} as const;

function operator(): { email: string; password: string; code: string } {
  const email = process.env.E2E_ADMIN_EMAIL;
  const password = process.env.E2E_ADMIN_PASSWORD;
  const code = process.env.E2E_ADMIN_ENROLLMENT_CODE;
  if (!email || !password || !code) {
    throw new Error("E2E_ADMIN_EMAIL, E2E_ADMIN_PASSWORD and E2E_ADMIN_ENROLLMENT_CODE are required (a fictional operator)");
  }
  return { email, password, code };
}

// An operator signs in with the password AND a passkey. The runner's one-use CLI
// enrollment code adds a virtual passkey (user verification on), then that passkey signs in.
async function signInOperator(page: Page): Promise<void> {
  const { email, password, code } = operator();
  const cdp = await page.context().newCDPSession(page);
  await cdp.send("WebAuthn.enable");
  await cdp.send("WebAuthn.addVirtualAuthenticator", { options: {
    protocol: "ctap2", transport: "internal", hasResidentKey: true, hasUserVerification: true,
    isUserVerified: true, automaticPresenceSimulation: true,
  } });
  await page.goto(`${ADMIN_URL}/login`);
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign in" }).click();
  await page.getByLabel("Enrollment code").fill(code);
  await page.getByRole("button", { name: "Continue" }).click();
  await page.getByRole("button", { name: "Create passkey" }).click();
  await expect(page.getByText("Passkey added. Sign in to continue.")).toBeVisible();
  await page.getByRole("button", { name: "Sign in" }).click();
  await page.getByRole("button", { name: "Use passkey" }).click();
  await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();
}

async function horizontalScroll(surface: Locator) {
  return surface.evaluate(node => {
    const css = getComputedStyle(node);
    return { overflow: node.scrollWidth > node.clientWidth, scheme: css.colorScheme, colors: css.scrollbarColor, left: node.scrollLeft };
  });
}

test("operator console keeps current navigation, 44 px Buttons and a themed overflowing nav", async ({ browser }) => {
  const context = await browser.newContext({ storageState: { cookies: [], origins: [] } });
  const page = await context.newPage();
  try {
    await page.setViewportSize({ width: 1280, height: 800 });
    await signInOperator(page);

    // One exposed navigation with the current destination marked, and it follows navigation.
    await expect(page.getByRole("link", { name: "Dashboard" })).toHaveAttribute("aria-current", "page");
    await page.getByRole("link", { name: "Audit log" }).click();
    await expect(page).toHaveURL(`${ADMIN_URL}/audit`);
    await expect(page.getByRole("link", { name: "Audit log" })).toHaveAttribute("aria-current", "page");
    await expect(page.getByRole("link", { name: "Dashboard" })).not.toHaveAttribute("aria-current", "page");

    // The canonical Button: text and icon-only both keep a 44 px hit rectangle.
    await expectTarget(page.getByRole("button", { name: "Sign out" }), 44);
    await expectTarget(page.getByRole("button", { name: "Toggle theme" }), 44);

    // Phone width: the header nav is the only nav, overflows sideways and is themed.
    await page.setViewportSize({ width: 390, height: 800 });
    const nav = page.locator("header nav");
    await expect(nav).toBeVisible();
    await expect(page.getByRole("link", { name: "Audit log" })).toHaveAttribute("aria-current", "page");
    expect(await horizontalScroll(nav)).toMatchObject({ overflow: true, scheme: "dark", colors: SCHEME.dark });
    await expectTarget(page.getByRole("button", { name: "Toggle theme" }), 44);

    await page.getByRole("button", { name: "Toggle theme" }).click();
    await expect.poll(async () => (await horizontalScroll(nav)).scheme).toBe("light");
    expect((await horizontalScroll(nav)).colors).toBe(SCHEME.light);
    // The theme change keeps focus on its own control.
    await expect(page.getByRole("button", { name: "Toggle theme" })).toBeFocused();

    // The thumb is usable: the nav really scrolls.
    await nav.evaluate(node => node.scrollBy({ left: 400 }));
    await expect.poll(async () => (await horizontalScroll(nav)).left).toBeGreaterThan(0);

    // Forced colors hand the scrollbar back to the system.
    await page.emulateMedia({ forcedColors: "active" });
    await expect.poll(async () => (await horizontalScroll(nav)).colors).toBe("auto");
  } finally {
    await context.close();
  }
});
