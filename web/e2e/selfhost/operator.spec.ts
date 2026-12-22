import { expect, test } from "@playwright/test";

/**
 * The first operator of a fresh install, with the default settings: the console answers on its
 * own port on this server, the enrollment code adds a passkey, and the operator signs in with
 * the password and that passkey. selfhost-gate.sh creates the operator with the CLI.
 */
test("the first operator adds a passkey and signs in to the console on its own port", async ({ page, context }) => {
  const cdp = await context.newCDPSession(page);
  await cdp.send("WebAuthn.enable");
  await cdp.send("WebAuthn.addVirtualAuthenticator", {
    options: {
      protocol: "ctap2",
      transport: "internal",
      hasResidentKey: true,
      hasUserVerification: true,
      isUserVerified: true,
      automaticPresenceSimulation: true,
    },
  });
  const signIn = async () => {
    await page.getByLabel("Email", { exact: true }).fill("operator@example.com");
    await page.getByLabel("Password", { exact: true }).fill(process.env.E2E_OPERATOR_PASSWORD!);
    await page.getByRole("button", { name: "Sign in", exact: true }).click();
  };

  await page.goto("https://admin.dossier.test:7402/");
  await signIn();
  await page.getByLabel("Enrollment code").fill(process.env.E2E_OPERATOR_CODE!);
  await page.getByRole("button", { name: "Continue" }).click();
  await page.getByRole("button", { name: "Create passkey" }).click();
  await expect(page.getByText("Passkey added. Sign in to continue.")).toBeVisible();

  await signIn();
  await page.getByRole("button", { name: "Use passkey" }).click();
  await expect(page.getByRole("link", { name: "Feature flags" })).toBeVisible();
});
