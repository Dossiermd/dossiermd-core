// A sign-up whose keys this browser cannot keep still returns its recovery phrase. The account
// exists once the finish lands, and the phrase is shown only once: an error here would lose it.
import { vi } from "vitest";
vi.unmock("@/lib/api");
vi.mock("@/lib/vaultCustody", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/vaultCustody")>();
  return { ...actual, storeVaultBundles: vi.fn(async () => { throw new Error("storage unavailable"); }) };
});

import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { api, clearTokens, type PendingOpaqueSignup } from "@/lib/api";
import { clearVaultCustody, setServerKeyConfirmHandler, storeVaultBundles } from "@/lib/vaultCustody";
import { FakeOpaqueServer, MAILED_CODE } from "@/test/opaqueServer";

const ACCEPTANCE = { age_confirmed: true, terms_version: "1", privacy_version: "1", health_consent: true } as never;

let server: FakeOpaqueServer;
beforeEach(() => {
  server = new FakeOpaqueServer();
  vi.stubGlobal("fetch", vi.fn(server.fetch));
  setServerKeyConfirmHandler(() => true);
});
afterEach(async () => {
  setServerKeyConfirmHandler(null);
  await clearVaultCustody();
  await clearTokens();
  localStorage.clear();
  vi.unstubAllGlobals();
});

describe("sign-up when this browser cannot store the keys", () => {
  it("returns the recovery phrase and says the keys were not stored", async () => {
    const pending = await api.opaqueRegister({
      email: "owner@example.com", password: "Correct-Horse-Battery-77!", display_name: "Owner",
      family_name: "Unit", country: "GB", acceptance: ACCEPTANCE,
    });
    const done = await (pending as PendingOpaqueSignup).finish(MAILED_CODE);
    expect(storeVaultBundles).toHaveBeenCalledOnce();
    expect(server.accounts.get("owner@example.com")).toBeDefined();
    expect(done.recovery_code!.split(" ")).toHaveLength(24);
    expect(done.keys_not_stored).toBe(true);
  });
});
