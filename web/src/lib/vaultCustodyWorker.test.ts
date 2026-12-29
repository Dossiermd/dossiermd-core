// With a SharedWorker the family and journal keys live in the worker only: the page keeps no
// copy of its own (it builds the reload share from what it just stored), so the page holds them
// only while handing them over.
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import {
  b64uEncode, concatBytes, ed25519PublicKeyFromSeed, ed25519Sign, utf8Bytes, xwingKeygenDerand,
  type SignedGrantEpochWire,
} from "@/lib/tnoCrypto";
import { handleRequest, type VaultWorkerRequest } from "@/workers/vaultSharedWorker";

/** A SharedWorker whose port answers through the real worker's `handleRequest`. */
class FakeSharedWorker {
  onerror: (() => void) | null = null;
  port = {
    onmessage: null as ((ev: MessageEvent) => void) | null,
    onmessageerror: null as (() => void) | null,
    start() {},
    postMessage: (msg: VaultWorkerRequest) => {
      void handleRequest(msg).then(
        (result) => this.port.onmessage?.({ data: { id: msg.id, ok: true, result } } as MessageEvent),
        (err: Error) => this.port.onmessage?.({ data: { id: msg.id, ok: false, error: err.message } } as MessageEvent),
      );
    },
  };
}

vi.stubGlobal("SharedWorker", FakeSharedWorker);
const custody = await import("@/lib/vaultCustody");

const familyId = "11111111-2222-3333-4444-555555555555";
const userId = "99999999-8888-7777-6666-555555555555";
const fill = (byte: number) => new Uint8Array(32).fill(byte);
const u64 = (n: number) => { const b = new Uint8Array(8); new DataView(b.buffer).setBigUint64(0, BigInt(n), false); return b; };

async function signedEpoch(): Promise<SignedGrantEpochWire> {
  const issuerSeed = fill(0x41);
  const epochKp = xwingKeygenDerand(fill(0x42));
  const now = Math.floor(Date.now() / 1000);
  const kid = "ep_worker_00001";
  const sig = await ed25519Sign(issuerSeed, concatBytes(utf8Bytes("dm-grant-epoch-v1|"), utf8Bytes(kid), u64(now - 60), u64(now + 3600), epochKp.publicKey));
  return { kid, issued_at: now - 60, expires_at: now + 3600, public_key: b64uEncode(epochKp.publicKey),
    issuer_public_key: b64uEncode(await ed25519PublicKeyFromSeed(issuerSeed)), signature: b64uEncode(sig) };
}

const bundle = () => ({ familyId, keyEpoch: 2, dkStandard: fill(0x11), dkPrivate: null, privVaultSeed: fill(0x12), privVaultPrivateSeed: null });

beforeAll(() => custody.setServerKeyConfirmHandler(() => true));
afterEach(async () => {
  await custody.clearVaultCustody();
  localStorage.clear();
  sessionStorage.clear();
});

describe("vault custody with a SharedWorker", () => {
  it("keeps no page copy of the family key once the worker holds it", async () => {
    await custody.storeVaultBundles([bundle()], await signedEpoch());
    expect(await custody.heldKeyEpoch(familyId)).toBe(2);
    expect((await custody.getUnlockedTier1ForEscrow(familyId))?.dkStandard).toEqual(fill(0x11));
    // Once the worker lets go of it, the page has nothing of its own to fall back on.
    await handleRequest({ id: 0, type: "CLEAR" });
    expect(await custody.hasVaultBundle(familyId)).toBe(false);
    expect(await custody.getUnlockedTier1ForEscrow(familyId)).toBeNull();
  });

  it("keeps no page copy of the journal key once the worker holds it", async () => {
    await custody.storeJournalKey(userId, fill(0x21));
    expect(await custody.hasJournalKey(userId)).toBe(true);
    await handleRequest({ id: 0, type: "CLEAR" });
    expect(await custody.hasJournalKey(userId)).toBe(false);
  });

  it("still writes a reload share holding the keys, so a reload restores them into the worker", async () => {
    await custody.storeVaultBundles([bundle()], await signedEpoch());
    await custody.storeJournalKey(userId, fill(0x21));
    // The worker loses its state (every tab closed): the reload share brings the keys back.
    await handleRequest({ id: 0, type: "CLEAR" });
    expect(await custody.hasVaultBundle(familyId)).toBe(false);
    expect(await custody.restoreVaultCustodyFromReloadShare()).toBe(true);
    expect(await custody.heldKeyEpoch(familyId)).toBe(2);
    expect(await custody.hasJournalKey(userId)).toBe(true);
  });

  it("still knows after a reload which family's key doesn't open, and forgets it at sign-out", async () => {
    const other = "22222222-3333-4444-5555-666666666666";
    await custody.storeVaultBundles([bundle()], await signedEpoch());
    sessionStorage.setItem("dm-unreadable-families-v1", JSON.stringify([[other, 3]])); // as the page before the reload left it
    await handleRequest({ id: 0, type: "CLEAR" });
    expect(await custody.restoreVaultCustodyFromReloadShare()).toBe(true);
    expect(custody.familyKeyState(other)).toBe("unreadable");
    expect(custody.familyKeyState(familyId)).toBeNull();

    // Another tab opens it in the shared worker: this one finds out when it looks again.
    await custody.recheckUnreadableFamily(other);
    expect(custody.familyKeyState(other)).toBe("unreadable");
    await handleRequest({ id: 0, type: "STORE_BUNDLES", bundles: [{ ...bundle(), familyId: other, keyEpoch: 3 }], epoch: null });
    await custody.recheckUnreadableFamily(other);
    expect(custody.familyKeyState(other)).toBeNull();

    sessionStorage.setItem("dm-unreadable-families-v1", JSON.stringify([[other, 5]]));
    await handleRequest({ id: 0, type: "CLEAR" });
    await custody.restoreVaultCustodyFromReloadShare();
    // The family's keys changed since: the copy that didn't open says nothing about the new one.
    custody.noteNeededKeyEpoch(other, 5);
    expect(custody.familyKeyState(other)).toBe("unreadable");
    custody.noteNeededKeyEpoch(other, 6);
    expect(custody.familyKeyState(other)).toBeNull();

    sessionStorage.setItem("dm-unreadable-families-v1", JSON.stringify([[other, 5]]));
    await handleRequest({ id: 0, type: "CLEAR" });
    await custody.restoreVaultCustodyFromReloadShare();
    custody.notePendingFamilyKeys({ family_keys: [{ family_id: other, key_epoch: 5 }] as never });
    expect(custody.familyKeyState(other)).toBe("unreadable");
    await custody.clearVaultCustody();
    expect(custody.familyKeyState(other)).toBeNull();
    expect(sessionStorage.getItem("dm-unreadable-families-v1")).toBeNull();
  });
});
