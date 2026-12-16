import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { runInNewContext } from "node:vm";
import { queryByLabelText, queryByRole, type ByRoleOptions } from "@testing-library/dom";
import ts from "typescript";
import { afterEach, expect, it } from "vitest";

// Exercise the real helper with accessible DOM queries, without the separately
// installed E2E runner or a server. Three-engine browser acceptance stays separate.
function roleQuery(root: HTMLElement, role: string, options: ByRoleOptions) {
  // Literal regexes from the helper's VM have a different RegExp prototype.
  const name = typeof options.name === "object" ? new RegExp(options.name.source, options.name.flags) : options.name;
  return queryByRole(root, role, { ...options, name });
}
interface FakeLocator {
  resolve: () => HTMLElement | null;
  getByRole: (role: string, options: ByRoleOptions) => FakeLocator;
  or: (other: FakeLocator) => FakeLocator;
  first: () => FakeLocator;
  isVisible: () => Promise<boolean>;
  fill: (value: string) => Promise<void>;
  check: () => Promise<void>;
  click: () => Promise<void>;
}
function locator(resolve: () => HTMLElement | null): FakeLocator {
  return {
    resolve,
    getByRole: (role: string, options: ByRoleOptions) => locator(() => roleQuery(resolve()!, role, options)),
    or: (other: FakeLocator) => locator(() => resolve() ?? other.resolve()),
    first: () => locator(resolve),
    isVisible: async () => resolve() !== null,
    fill: async (value: string) => { (resolve() as HTMLInputElement).value = value; },
    check: async () => { (resolve() as HTMLInputElement).checked = true; },
    click: async () => { resolve()!.click(); },
  };
}

const exports: Record<string, (...args: unknown[]) => Promise<void>> = {};
runInNewContext(ts.transpileModule(
  // `import.meta` cannot be evaluated as CommonJS: the helper only uses it to find the repo root
  // for the disposable-stack admission reset, which this test never reaches (no E2E_BROWSER_PROJECT).
  readFileSync("e2e/tests/helpers.ts", "utf8").replaceAll("import.meta.url", JSON.stringify("file:///repo/web/e2e/tests/helpers.ts")),
  { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2021 } },
).outputText, {
  exports,
  process: { env: {} },
  URL,
  require: (name: string) => {
    if (name === "node:url") return { fileURLToPath };
    if (name === "node:child_process") return { execFileSync: () => { throw new Error("the admission reset must not run here"); } };
    // The API-side sign-up helpers use the client's key custody; the browser sign-in never does,
    // so any call here fails rather than being silently stubbed. The one exception is the
    // module-load trust of the stack's keys for that Node-side sign-up (`setServerKeyConfirmHandler`).
    if (name === "../../src/lib/vaultCustody") {
      return new Proxy({}, { get: (_target, key) => key === "setServerKeyConfirmHandler"
        ? (handler: () => boolean) => { expect(handler()).toBe(true); }
        : () => { throw new Error(`vaultCustody.${String(key)} must not run in signIn`); } });
    }
    expect(name).toBe("@playwright/test");
    return { expect: (target: FakeLocator) => ({
      toBeHidden: async () => { expect(target.resolve()).toBeNull(); },
      toBeVisible: async () => { expect(target.resolve()).not.toBeNull(); },
    }) };
  },
});

const user = { email: "synthetic@example.com", password: "Synthetic-password" };
function pageAfterConsent(onboarding: boolean, { serverKeyPrompt = false } = {}) {
  document.body.innerHTML = `<label>Email<input /></label><label>Password<input /></label><button>Sign in</button>`;
  queryByRole(document.body, "button", { name: "Sign in" })!.onclick = () => {
    expect((queryByLabelText(document.body, "Email") as HTMLInputElement).value).toBe(user.email);
    expect((queryByLabelText(document.body, "Password") as HTMLInputElement).value).toBe(user.password);
    if (!serverKeyPrompt) return showDisclaimer();
    // A browser that has never seen this stack's server keys asks first (AuthProvider).
    document.body.innerHTML = `<div role="dialog" aria-label="Verify server security keys">
      <button>Cancel</button><button>Trust this server</button></div>`;
    queryByRole(document.body, "button", { name: "Trust this server" })!.onclick = showDisclaimer;
  };
  function showDisclaimer() {
    document.body.innerHTML = `<div role="dialog" aria-label="Before you start">
      <label><input type="checkbox" />This does not provide medical advice</label>
      <button>I understand — continue</button></div>`;
    queryByRole(document.body, "button", { name: "I understand — continue" })!.onclick = () => {
      expect((queryByRole(document.body, "checkbox") as HTMLInputElement).checked).toBe(true);
      // Radix's welcome modal removes the background chrome from role queries.
      document.body.innerHTML = onboarding
        ? `<div aria-hidden="true"><button>Quick add</button></div>
           <div role="dialog" aria-label="Welcome to DossierMD"><button>Get started</button></div>`
        : `<button>Quick add</button>`;
    };
  }
  return {
    goto: async (path: string) => { expect(path).toBe("/login"); },
    getByLabel: (name: string) => locator(() => queryByLabelText(document.body, name)),
    getByRole: (role: string, options: ByRoleOptions) => locator(() => roleQuery(document.body, role, options)),
  };
}

afterEach(() => { document.body.innerHTML = ""; });

it("finishes sign-in at the welcome modal while Quick add is inaccessible", async () => {
  await exports.signIn(pageAfterConsent(true), user, { onboarding: true });
  expect(queryByRole(document.body, "button", { name: "Quick add" })).toBeNull();
  expect(queryByRole(document.body, "button", { name: "Get started" })).not.toBeNull();
});

it("keeps the default completed-onboarding journey waiting for app chrome", async () => {
  await exports.signIn(pageAfterConsent(false), user);
  expect(queryByRole(document.body, "button", { name: "Quick add" })).not.toBeNull();
});

it("trusts the server keys when the first sign-in asks, then accepts the disclaimer", async () => {
  await exports.signIn(pageAfterConsent(false, { serverKeyPrompt: true }), user);
  expect(queryByRole(document.body, "dialog", { name: "Verify server security keys" })).toBeNull();
  expect(queryByRole(document.body, "button", { name: "Quick add" })).not.toBeNull();
});

it("does not accept app chrome when the caller needs the welcome wizard", async () => {
  await expect(exports.signIn(pageAfterConsent(false), user, { onboarding: true })).rejects.toThrow();
});
