// Claiming a family restored from a backup with the operator's one-time link, driven end to end
// against the in-test server half (src/test/opaqueServer.ts): the recovery phrase opens the
// family's keys here, the password opens this login's own, and neither is ever on the wire.
import { vi } from "vitest";
vi.unmock("@/lib/api");

import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { api, clearTokens, type PendingOpaqueSignup } from "@/lib/api";
import {
  claimRestoredFamily,
  forgetAccountNeedsSecretKey,
  parseClaimFragment,
  RECOVERY_PHRASE_MISMATCH,
} from "@/lib/opaqueAccount";
import { captureCapability } from "@/lib/capabilityTransport";
import { clearVaultCustody, hasVaultBundle, setServerKeyConfirmHandler } from "@/lib/vaultCustody";
import { expectNeverOnWire, FakeOpaqueServer, MAILED_CODE } from "@/test/opaqueServer";

const PASSWORD = "Correct-Horse-Battery-77!";
const CLAIMANT_PASSWORD = "A-Different-Claimant-Phrase-9!";
const TOKEN = "claim-token-0123456789abcdefghij";
const ACCEPTANCE = { age_confirmed: true, terms_version: "1", privacy_version: "1", health_consent: true } as never;

let server: FakeOpaqueServer;
beforeEach(() => {
  server = new FakeOpaqueServer();
  vi.stubGlobal("fetch", vi.fn(server.fetch));
  setServerKeyConfirmHandler(() => true);
});
afterEach(async () => {
  setServerKeyConfirmHandler(null);
  forgetAccountNeedsSecretKey();
  await clearVaultCustody();
  await clearTokens();
  localStorage.clear();
  vi.unstubAllGlobals();
});

async function signUp(email: string, password: string) {
  const pending = await api.opaqueRegister({ email, password, display_name: "Owner", family_name: "Unit", country: "GB", acceptance: ACCEPTANCE });
  const done = await (pending as PendingOpaqueSignup).finish(MAILED_CODE);
  const account = server.accounts.get(email)!;
  const family = [...server.families.values()].find((f) => f.roles.get(account.user_id) === "owner")!;
  forgetAccountNeedsSecretKey();
  return { phrase: done.recovery_code!, userId: account.user_id, familyId: family.family_id };
}

/** A family as a restore leaves it: its keys stay, nobody holds a login on it, and the operator
 *  has issued a claim link. Then the claimant signs up (their own new family) and is signed in. */
async function restoredFamilyAndClaimant() {
  const restored = await signUp("restored@example.com", PASSWORD);
  const row = server.families.get(restored.familyId)!;
  row.roles.clear();
  row.wraps.clear();
  server.claims.set(restored.familyId, TOKEN);
  await clearVaultCustody();
  await clearTokens();
  const claimant = await signUp("claimant@example.com", CLAIMANT_PASSWORD);
  server.requests.length = 0;
  return { restored, claimant };
}

describe("claimRestoredFamily", () => {
  it("makes the claimant owner with its own key copy and replaces its family; no secret on the wire", async () => {
    const { restored, claimant } = await restoredFamilyAndClaimant();
    const done = await claimRestoredFamily({
      familyId: restored.familyId, token: TOKEN, replaceFamilyId: claimant.familyId,
      email: "claimant@example.com", password: CLAIMANT_PASSWORD, phrase: restored.phrase,
      secondFactor: async () => ({}),
    });
    expect(done.family_id).toBe(restored.familyId);
    const row = server.families.get(restored.familyId)!;
    expect(row.roles.get(claimant.userId)).toBe("owner");
    expect(row.wraps.get(claimant.userId)?.signer).toBe(claimant.userId);
    expect(server.families.has(claimant.familyId)).toBe(false);
    expect(server.claims.has(restored.familyId)).toBe(false);
    // The claimed family opens in this browser straight away, through the new key copy.
    expect(await hasVaultBundle(restored.familyId)).toBe(true);
    expectNeverOnWire(server, CLAIMANT_PASSWORD, restored.phrase);
  });

  it("checks the phrase on this device: a wrong one sends no finish", async () => {
    const { restored, claimant } = await restoredFamilyAndClaimant();
    const wrong = restored.phrase.split(" ").reverse().join(" ");
    await expect(claimRestoredFamily({
      familyId: restored.familyId, token: TOKEN, replaceFamilyId: claimant.familyId,
      email: "claimant@example.com", password: CLAIMANT_PASSWORD, phrase: wrong,
      secondFactor: async () => ({}),
    })).rejects.toThrow(RECOVERY_PHRASE_MISMATCH);
    expect(server.requests.map((r) => r.path)).not.toContain("/family-claims/finish");
    expect(server.families.get(restored.familyId)!.roles.size).toBe(0);
    expect(server.families.has(claimant.familyId)).toBe(true);
  });
});

describe("parseClaimFragment", () => {
  it("reads the family and token, and refuses a link missing either", () => {
    const id = "0b9f3e6a-1c2d-4e5f-8a9b-0c1d2e3f4a5b";
    expect(parseClaimFragment(`#family=${id}&claim=${TOKEN}`)).toEqual({ familyId: id, token: TOKEN });
    expect(parseClaimFragment(`#family=${id}`)).toBeNull();
    expect(parseClaimFragment(`#family=not-a-uuid&claim=${TOKEN}`)).toBeNull();
    expect(parseClaimFragment(`#family=${id}&claim=short`)).toBeNull();
    expect(parseClaimFragment("")).toBeNull();
    expect(parseClaimFragment(`#family=${id}&token=${TOKEN}`)).toBeNull();
  });

  it("survives the start-up capability capture, which clears a `token` fragment", () => {
    const id = "0b9f3e6a-1c2d-4e5f-8a9b-0c1d2e3f4a5b";
    const hash = `#family=${id}&claim=${TOKEN}`;
    expect(captureCapability({ pathname: "/claim-family", search: "", hash })).toBeNull();
  });
});
