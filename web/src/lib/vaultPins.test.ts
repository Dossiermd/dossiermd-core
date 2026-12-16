// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from "vitest";

// The bundled pins for this origin: a primary issuer key and one backup, as an operator ships
// them ahead of a server-key rotation. `vi.hoisted` because the mock factory runs first.
const pins = vi.hoisted(() => ({ hosts: {} as Record<string, unknown> }));
vi.mock("../../../shared/tno-pins.json", () => ({ default: pins }));

import { b64uEncode, concatBytes, ed25519PublicKeyFromSeed, ed25519Sign, utf8Bytes, xwingKeygenDerand, type SignedGrantEpochWire } from "./tnoCrypto";
import {
  SERVER_KEY_MISMATCH_MESSAGE,
  cacheVaultEpoch,
  clearVaultCustody,
  ensureServerKeysPinned,
  readStoredServerPin,
  setServerKeyConfirmHandler,
  storeVaultBundles,
  vaultGrantHeaderForRequest,
} from "./vaultCustody";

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

describe("bundled server-key pins with a backup issuer key", () => {
  const familyId = "11111111-2222-3333-4444-555555555555";
  const path = `/families/${familyId}/members`;

  afterEach(async () => {
    setServerKeyConfirmHandler(null);
    await clearVaultCustody();
    localStorage.clear();
  });

  it("keeps sealing grants after the server rotates to the pinned backup key, and never to an unpinned one", async () => {
    const primary = await signedEpoch(0x41, "ep_primary_0001");
    const backup = await signedEpoch(0x99, "ep_backup_00001");
    const unpinned = await signedEpoch(0x55, "ep_unpinned_001");
    // In place: the module read `hosts` once, at import.
    pins.hosts[window.location.hostname] = {
      issuer_ed25519_b64u: primary.issuer_public_key,
      recovery_xwing_sha256_hex: null,
      issuer_ed25519_backup_b64u: [backup.issuer_public_key],
      recovery_xwing_sha256_backup_hex: [],
    };
    const confirm = vi.fn().mockResolvedValue(true);
    setServerKeyConfirmHandler(confirm);

    await storeVaultBundles(
      [{ familyId, keyEpoch: 1, dkStandard: new Uint8Array(32).fill(0x11), dkPrivate: null, privVaultSeed: null, privVaultPrivateSeed: null }],
      primary,
    );
    expect(await vaultGrantHeaderForRequest(path, "GET", "bearer")).toBeTruthy();

    // Rotation: the next epoch is signed by the backup key. It was refused as a "changed" key,
    // which locked every client out until a new build shipped.
    await cacheVaultEpoch(backup);
    expect(await vaultGrantHeaderForRequest(path, "GET", "bearer")).toBeTruthy();

    // A key in neither list is refused, and the grant stays under the last authenticated epoch.
    await expect(cacheVaultEpoch(unpinned)).rejects.toThrow(SERVER_KEY_MISMATCH_MESSAGE);
    // A bundled pin never prompts and never writes a first-use pin.
    expect(confirm).not.toHaveBeenCalled();
    expect(readStoredServerPin()).toBeNull();
  });
});

describe("first-use pin confirmations that overlap", () => {
  afterEach(async () => {
    setServerKeyConfirmHandler(null);
    await clearVaultCustody();
    localStorage.clear();
  });

  // Two prompts for one server, one with the recovery key and one for the issuer alone (an epoch
  // cached from a response while the sign-in's prompt was open), both answered by one "Trust".
  // The issuer-only write landed last and replaced the pinned recovery hash with null.
  it("an issuer-only confirmation never removes the recovery hash a concurrent one pinned", async () => {
    delete pins.hosts[window.location.hostname]; // a first-use server, with no bundled pin
    const epoch = await signedEpoch(0x61, "ep_overlap_0001");
    const pubRecovery = xwingKeygenDerand(new Uint8Array(32).fill(0x24)).publicKey;
    const waiting: Array<{ recovery: string | null; resolve: (v: boolean) => void }> = [];
    let bothAsked!: () => void;
    const asked = new Promise<void>((r) => { bothAsked = r; });
    setServerKeyConfirmHandler((req) => new Promise<boolean>((resolve) => {
      waiting.push({ recovery: req.recoverySha256Hex, resolve });
      if (waiting.length === 2) bothAsked();
    }));
    const withRecovery = ensureServerKeysPinned({ epoch, pubRecovery });
    const issuerOnly = ensureServerKeysPinned({ epoch });
    await asked;
    // The recovery-key request is answered (and written) first, the issuer-only one after.
    waiting.find((w) => w.recovery !== null)!.resolve(true);
    const pinned = await withRecovery;
    expect(pinned.recoverySha256).toMatch(/^[0-9a-f]{64}$/);
    waiting.find((w) => w.recovery === null)!.resolve(true);
    await issuerOnly;
    expect(readStoredServerPin()).toEqual({ issuer_pk: epoch.issuer_public_key, recovery_sha256: pinned.recoverySha256 });
  });
});
