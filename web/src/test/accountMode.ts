import { vi } from "vitest";
import { api } from "@/lib/api";
import { forgetAccountCredentialKind } from "@/lib/opaqueAccount";
import { primeServerPasswordMode } from "@/lib/useServerPasswordMode";

// A suite may replace the api module (`vi.mock`) while the module's own functions keep using
// the real object, so the answers are installed on both.
const actual = (await vi.importActual<typeof import("@/lib/api")>("@/lib/api")).api;
const both = <K extends "vaultEpoch" | "vaultKeys">(method: K, answer: unknown) => {
  for (const target of new Set([api, actual])) {
    if (typeof target[method] === "function") vi.spyOn(target, method).mockResolvedValue(answer as never);
    // A suite that replaced the api with a hand-written object gets the answer as a plain stub.
    else (target as Record<string, unknown>)[method] = vi.fn().mockResolvedValue(answer);
  }
};

/**
 * The server and account kind a test describes. The client reads both BEFORE it sends any
 * credential (`serverRequiresOpaque` from the public `GET /auth/vault-epoch`,
 * `accountCredentialKind` from the login's own `GET /auth/vault-keys`), so a test of the
 * password-era flows states that it runs against a password-era server or a password-hash
 * account. The flows of a login whose password is never sent have their own suites
 * (`lib/opaqueAccount.test.ts`, `components/OpaqueAccountForms.test.tsx`).
 */
export function passwordEraServer(): void {
  primeServerPasswordMode(false);
  both("vaultEpoch", { epoch: {}, tno_mode: "compat", recovery_escrow_enabled: false, pub_recovery: null });
}

/** A server whose logins never send their password (`tno_mode: "enforce"`). */
export function passwordNeverSentServer(): void {
  primeServerPasswordMode(true);
  both("vaultEpoch", { epoch: {}, tno_mode: "enforce", recovery_escrow_enabled: false, pub_recovery: null });
}

/** The signed-in login is a password-hash account: it holds no password-wrapped keys. */
export function passwordHashAccount(): void {
  forgetAccountCredentialKind();
  both("vaultKeys", {
    user_id: "00000000-0000-4000-8000-000000000001", has_secret_key: false, wrapped_user_keys: null,
    family_keys: [], pending_family_keys: [], demo_bundles: [], vault_epoch: {},
  });
}
