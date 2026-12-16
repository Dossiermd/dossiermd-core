// @vitest-environment jsdom
import { describe, expect, it } from "vitest";
import { b64uEncode, concatBytes, ed25519PublicKeyFromSeed, ed25519Sign, utf8Bytes, xwingKeygenDerand, type SignedGrantEpochWire } from "../lib/tnoCrypto";
import { handleRequest } from "./vaultSharedWorker";

async function signedEpoch(issuerFill: number, kid: string): Promise<SignedGrantEpochWire> {
  const issuerSeed = new Uint8Array(32).fill(issuerFill);
  const epochKp = xwingKeygenDerand(new Uint8Array(32).fill(0x42));
  const now = Math.floor(Date.now() / 1000);
  const u64 = (n: number) => {
    const b = new Uint8Array(8);
    new DataView(b.buffer).setBigUint64(0, BigInt(n), false);
    return b;
  };
  const msg = concatBytes(utf8Bytes("dm-grant-epoch-v1|"), utf8Bytes(kid), u64(now - 60), u64(now + 3600), epochKp.publicKey);
  return {
    kid,
    issued_at: now - 60,
    expires_at: now + 3600,
    public_key: b64uEncode(epochKp.publicKey),
    issuer_public_key: b64uEncode(await ed25519PublicKeyFromSeed(issuerSeed)),
    signature: b64uEncode(await ed25519Sign(issuerSeed, msg)),
  };
}

describe("vault SharedWorker", () => {
  const familyId = "11111111-2222-3333-4444-555555555555";
  const seal = (extra: { includePrivate?: boolean; includeBlindSeeds?: boolean } = {}) =>
    handleRequest({ id: 1, type: "SEAL_GRANT", familyId, bearerToken: "bearer", method: "GET", path: `/families/${familyId}/members`, ...extra });

  const store = (epoch: SignedGrantEpochWire, pinnedIssuer?: string) =>
    handleRequest({
      id: 1,
      type: "STORE_BUNDLES",
      bundles: [{ familyId, keyEpoch: 1, dkStandard: new Uint8Array(32).fill(0x11), dkPrivate: null, privVaultSeed: null, privVaultPrivateSeed: null }],
      epoch,
      pinnedIssuer,
    });

  it("keeps its issuer pin while it holds keys: another page cannot re-pin it and have them sealed elsewhere", async () => {
    const primary = await signedEpoch(0x41, "ep_primary_0001");
    const attacker = await signedEpoch(0x99, "ep_attacker_001");
    await store(primary, primary.issuer_public_key);
    expect(await seal()).toBeTruthy();

    // With no issuer named, the first key seen stays pinned.
    await expect(handleRequest({ id: 2, type: "SET_EPOCH", epoch: attacker })).rejects.toThrow(/issuer key mismatch/);
    // Naming another issuer does not move the pin either while keys are held.
    await expect(
      handleRequest({ id: 3, type: "SET_EPOCH", epoch: attacker, pinnedIssuer: attacker.issuer_public_key }),
    ).rejects.toThrow(/issuer key mismatch/);
    await expect(store(attacker, attacker.issuer_public_key)).rejects.toThrow(/issuer key mismatch/);
    // The held epoch is still the primary's, so grants still seal to it.
    expect(await seal()).toBeTruthy();
    await handleRequest({ id: 5, type: "CLEAR" });
  });

  it("drops the pin with the keys on CLEAR, so the next keys stored name it again", async () => {
    const primary = await signedEpoch(0x41, "ep_primary_0001");
    const backup = await signedEpoch(0x99, "ep_backup_00001");
    await store(primary, primary.issuer_public_key);
    await handleRequest({ id: 2, type: "CLEAR" });
    expect(await seal()).toBeNull();
    // A server key rotated to a pinned backup is adopted with the next keys.
    await store(backup, backup.issuer_public_key);
    expect(await seal()).toBeTruthy();
    await handleRequest({ id: 3, type: "CLEAR" });
  });
});
