import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

/**
 * Every form that confirms the current password goes through the ONE helper
 * (`lib/useReauthPasskey.ts`: `usePasswordProof`, `usePasswordProofOmitting`,
 * `useReauthPasskey(...).reauth`, or `useReauthForm`, which wraps it). The helper is what keeps
 * the password off the wire, so a call site that skips it would post the typed password. This gate reads the sources: a file that calls one of
 * the re-authenticated routes must use the helper, and no file may put a typed password under
 * `current_password` itself.
 */
const ROUTES = [
  "leaveFamily", "moveOutMember", "deleteMember", "createUnit", "eraseFamily", "closeAccount",
  "createClaimGrant", "createApiToken", "twofaSetup", "twofaEnable", "twofaDisable",
  "passkeyRegisterBegin", "deletePasskey", "reissueRecoveryPhrase", "cancelResetHold", "stepUp",
];
const HELPER = /\b(usePasswordProof|usePasswordProofOmitting|useReauthForm)\b|\.reauth\(/;
// The email change builds its own proof and rebind, and `api.changeEmail` sends only those fields.
const EMAIL_PROOF = /opaqueEmailChangeFields\([\s\S]{0,700}api\.changeEmail\(/;

function sources(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const path = join(dir, entry.name);
    if (entry.isDirectory()) return entry.name === "test" ? [] : sources(path);
    return /\.(ts|tsx)$/.test(entry.name) && !/\.(test|stories)\.|\.gen\.ts$/.test(entry.name) ? [path] : [];
  });
}
const files = sources(join(process.cwd(), "src")).map((path) => ({ path, text: readFileSync(path, "utf8") }));
const callers = (method: string) => files.filter((f) => !f.path.endsWith("lib/api.ts") && new RegExp(`\\bapi\\.${method}\\(`).test(f.text));

describe("password confirmation call sites", () => {
  it.each(ROUTES)("api.%s is only called from a file that uses the canonical password proof", (method) => {
    const found = callers(method);
    expect(found.length, `no caller of api.${method} was found: update this list`).toBeGreaterThan(0);
    for (const file of found) expect(HELPER.test(file.text), `${file.path} calls api.${method} without the password-proof helper`).toBe(true);
  });

  it("api.changeEmail is reached only after its proof was built", () => {
    const found = callers("changeEmail");
    expect(found.length).toBeGreaterThan(0);
    for (const file of found) expect(EMAIL_PROOF.test(file.text), `${file.path}: api.changeEmail must follow its proof`).toBe(true);
  });

  // A sign-in start is charged as a failed sign-in attempt that only a completed sign-in clears.
  // A signed-in flow that needs the password-derived key uses `currentPasswordKey` (re-auth
  // start + finish) instead: five unfinished sign-in starts would lock the person out.
  it("only the sign-in itself starts a login exchange", () => {
    const all = sources(join(process.cwd(), "src")).map((path) => ({ path, text: readFileSync(path, "utf8") }));
    const starts = all.flatMap((f) => (f.text.match(/\bapi\.opaqueLoginStart\(/g) ?? []).map(() => f.path));
    expect(starts.map((p) => p.replace(/^.*\/src\//, "src/"))).toEqual(["src/lib/api.ts"]);
    const api = all.find((f) => f.path.endsWith("lib/api.ts"))!.text;
    const signin = api.slice(api.indexOf("  opaqueLogin: async"), api.indexOf("  completeOpaqueFactor:"));
    expect(signin).toContain("api.opaqueLoginStart(");
    const unlock = api.slice(api.indexOf("  unlockVaultInPlace: async"), api.indexOf("  unlockDemoVaultIfNeeded:"));
    expect(unlock).toContain("currentPasswordKey(");
    expect(unlock).not.toContain("opaqueLoginStart");
  });

  // A mailed code's grant lifts the wait, and the wait is on the start of the password proof. Only a
  // sign-in, a request a passkey confirms without a password, and the two starts that the recovery
  // card sends itself (72-hour recovery, Secret Key) take the grant themselves.
  it("a password-confirmed form hands its grant to the proof, never to its own body", () => {
    const takers = files.flatMap((f) => (f.text.match(/\b(?:owner|admission)\.take\(\)/g) ?? []).map(() => f.path.replace(/^.*\/src\//, "")));
    expect(takers.sort()).toEqual([...Array(3).fill("components/SecurityCards.tsx"), "lib/useRecentAuth.tsx", "pages/LoginPage.tsx"]);
  });

  it("no component puts a typed password under a re-auth field itself", () => {
    const offenders = files
      .filter((f) => !/lib\/(api|opaqueAccount|useReauthPasskey)\.ts$/.test(f.path))
      .filter((f) => /\bcurrent_password\s*:\s*[A-Za-z]/.test(f.text));
    expect(offenders.map((f) => f.path)).toEqual([]);
  });
});
