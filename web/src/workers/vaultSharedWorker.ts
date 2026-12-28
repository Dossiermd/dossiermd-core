/**
 * SharedWorker RAM custody for TNO v3 unwrapped `VaultKeyBundle`s and `SignedGrantEpochWire`.
 *
 * Keeping the unwrapped bundles inside a `SharedWorker` shares custody across same-origin tabs
 * without placing raw key bytes on `window` or `localStorage`, and seals `X-Vault-Grant` headers
 * inside the worker boundary so `dkStandard` / `dkPrivate` never cross `postMessage` on requests.
 */

import {
  unwrapUnderFamilyKey,
  unwrapWithVaultSeed,
  wrapUnderFamilyKey,
} from "../lib/outwardSeal";
import {
  b64uDecode,
  decryptJournalProse,
  encryptJournalProse,
  sealVaultGrant,
  vaultPublicKeyFromSeed,
  verifyGrantEpoch,
  zeroizeBytes,
  type SignedGrantEpochWire,
  type VaultKeyBundle,
} from "../lib/tnoCrypto";

interface WorkerState {
  epoch: SignedGrantEpochWire | null;
  pinnedIssuerPublicKey: Uint8Array | null;
  clockSkewSec: number;
  bundles: Map<string, VaultKeyBundle>;
  /** Client-only `0x04` journal keys (`VK_Journal`), keyed by lowercase `userId`. NEVER enters `SEAL_GRANT`. */
  journalKeys: Map<string, Uint8Array>;
}

const state: WorkerState = {
  epoch: null,
  pinnedIssuerPublicKey: null,
  clockSkewSec: 0,
  bundles: new Map(),
  journalKeys: new Map(),
};

function wipeBundle(b: VaultKeyBundle): void {
  zeroizeBytes(b.dkStandard);
  zeroizeBytes(b.dkPrivate);
  zeroizeBytes(b.privVaultSeed);
  zeroizeBytes(b.privVaultPrivateSeed);
}

function clearAll(): void {
  for (const b of state.bundles.values()) wipeBundle(b);
  state.bundles.clear();
  for (const k of state.journalKeys.values()) zeroizeBytes(k);
  state.journalKeys.clear();
  // The issuer pin goes with the keys: the page names it again with the next keys it stores.
  state.pinnedIssuerPublicKey = null;
  state.epoch = null;
  state.clockSkewSec = 0;
}

function clampClockSkewSec(skew: number): number {
  return Math.abs(skew) <= 900 ? skew : 0;
}

export type VaultWorkerRequest =
  | {
      id: number;
      type: "SET_EPOCH";
      epoch: SignedGrantEpochWire;
      clockSkewSec?: number;
      /** The issuer key (base64url) the page authenticated this epoch against. */
      pinnedIssuer?: string;
    }
  | {
      id: number;
      type: "STORE_BUNDLES";
      bundles: VaultKeyBundle[];
      epoch?: SignedGrantEpochWire | null;
      clockSkewSec?: number;
      pinnedIssuer?: string;
    }
  | { id: number; type: "HAS_BUNDLE"; familyId: string }
  | { id: number; type: "GET_TIER1_ESCROW"; familyId: string }
  | { id: number; type: "LIST_BUNDLES" }
  | { id: number; type: "STORE_JOURNAL_KEY"; userId: string; vkJournal: Uint8Array }
  | { id: number; type: "HAS_JOURNAL_KEY"; userId: string }
  | {
      id: number;
      type: "SEAL_JOURNAL";
      authorUserId: string;
      entryDateIso: string;
      plaintext: string;
      familyId?: string | null;
      entryId?: string | null;
    }
  | {
      id: number;
      type: "OPEN_JOURNAL";
      authorUserId: string;
      entryDateIso: string;
      encryptedTextB64: string;
      familyId?: string | null;
      entryId?: string | null;
    }
  | {
      id: number;
      type: "SEAL_GRANT";
      familyId: string;
      bearerToken: string;
      method: string;
      path: string;
      nowSec?: number;
      clockSkewSec?: number;
      includePrivate?: boolean;
      includeBlindSeeds?: boolean;
    }
  /** ADR-0061: seal a secret under DK_Standard (slot 1) or DK_Private (slot 2). */
  | { id: number; type: "OUTWARD_WRAP"; familyId: string; slot: number; secret: Uint8Array; aad: Uint8Array }
  | { id: number; type: "OUTWARD_UNWRAP"; familyId: string; value: Uint8Array; aad: Uint8Array }
  /** ADR-0061: open an X-Wing wrap addressed to this family's standard vault key. */
  | { id: number; type: "VAULT_UNWRAP_XWING"; familyId: string; wrapped: Uint8Array; aad: Uint8Array }
  | { id: number; type: "VAULT_PUBLIC_KEY"; familyId: string }
  | { id: number; type: "CLEAR" };

export type VaultWorkerResponse =
  | { id: number; ok: true; result: unknown }
  | { id: number; ok: false; error: string };

/**
 * The page holds the pins (`shared/tno-pins.json` or the confirmed first-use pin) and names the
 * issuer key it authenticated an epoch against. The worker adopts that key while it holds
 * no family keys, and at no other time: any same-origin page can message this worker, and a
 * pin it could change while keys are held would let it have every key sealed to an epoch of
 * its own. Once keys are held the pin changes only through CLEAR, which drops the keys with
 * it. With no key named, the first issuer seen stays pinned.
 */
function adoptPinnedIssuer(pinnedIssuer: string | undefined): void {
  if (!pinnedIssuer || state.bundles.size > 0) return;
  const key = b64uDecode(pinnedIssuer);
  if (key.length === 32) state.pinnedIssuerPublicKey = key;
}

export async function handleRequest(msg: VaultWorkerRequest): Promise<unknown> {
  switch (msg.type) {
    case "SET_EPOCH": {
      adoptPinnedIssuer(msg.pinnedIssuer);
      const nextSkew =
        typeof msg.clockSkewSec === "number" && Number.isFinite(msg.clockSkewSec)
          ? clampClockSkewSec(msg.clockSkewSec)
          : state.clockSkewSec;
      const nowSec = Math.floor(Date.now() / 1000) + nextSkew;
      await verifyGrantEpoch(msg.epoch, state.pinnedIssuerPublicKey ?? undefined, nowSec);
      if (state.epoch && msg.epoch.issued_at + 3600 < state.epoch.issued_at) {
        throw new Error("grant epoch rollback rejected");
      }
      if (!state.pinnedIssuerPublicKey) {
        state.pinnedIssuerPublicKey = b64uDecode(msg.epoch.issuer_public_key);
      }
      state.epoch = msg.epoch;
      state.clockSkewSec = nextSkew;
      return true;
    }
    case "STORE_BUNDLES": {
      if (typeof msg.clockSkewSec === "number" && Number.isFinite(msg.clockSkewSec)) {
        state.clockSkewSec = clampClockSkewSec(msg.clockSkewSec);
      }
      let epoch = msg.epoch ?? null;
      if (epoch) {
        adoptPinnedIssuer(msg.pinnedIssuer);
        const nowSec = Math.floor(Date.now() / 1000) + state.clockSkewSec;
        try {
          await verifyGrantEpoch(epoch, state.pinnedIssuerPublicKey ?? undefined, nowSec);
        } catch (err) {
          if (err instanceof Error && err.message === "grant epoch outside validity window") {
            epoch = null;
            if (state.epoch && state.epoch.expires_at + 300 < nowSec) {
              state.epoch = null;
            }
          } else {
            throw err;
          }
        }
        if (epoch) {
          if (state.epoch && epoch.issued_at + 3600 < state.epoch.issued_at) {
            throw new Error("grant epoch rollback rejected");
          }
          if (!state.pinnedIssuerPublicKey) {
            state.pinnedIssuerPublicKey = b64uDecode(epoch.issuer_public_key);
          }
          state.epoch = epoch;
        }
      }
      for (const incoming of msg.bundles) {
        const key = incoming.familyId.toLowerCase();
        const prev = state.bundles.get(key);
        if (prev) wipeBundle(prev);
        state.bundles.set(key, {
          familyId: incoming.familyId,
          keyEpoch: incoming.keyEpoch,
          dkStandard: new Uint8Array(incoming.dkStandard),
          dkPrivate: incoming.dkPrivate ? new Uint8Array(incoming.dkPrivate) : null,
          privVaultSeed: incoming.privVaultSeed ? new Uint8Array(incoming.privVaultSeed) : null,
          privVaultPrivateSeed: incoming.privVaultPrivateSeed
            ? new Uint8Array(incoming.privVaultPrivateSeed)
            : null,
        });
      }
      return state.bundles.size;
    }
    case "HAS_BUNDLE": {
      return state.bundles.has(msg.familyId.toLowerCase());
    }
    case "GET_TIER1_ESCROW": {
      const b = state.bundles.get(msg.familyId.toLowerCase());
      if (!b || !b.privVaultSeed) return null;
      return {
        dkStandard: new Uint8Array(b.dkStandard),
        privVaultSeed: new Uint8Array(b.privVaultSeed),
      };
    }
    case "LIST_BUNDLES": {
      return Array.from(state.bundles.values()).map((b) => ({
        familyId: b.familyId,
        keyEpoch: b.keyEpoch,
      }));
    }
    case "STORE_JOURNAL_KEY": {
      const k = msg.userId.toLowerCase();
      const prev = state.journalKeys.get(k);
      if (prev) zeroizeBytes(prev);
      state.journalKeys.set(k, new Uint8Array(msg.vkJournal));
      return true;
    }
    case "HAS_JOURNAL_KEY": {
      return state.journalKeys.has(msg.userId.toLowerCase());
    }
    case "SEAL_JOURNAL": {
      const vk = state.journalKeys.get(msg.authorUserId.toLowerCase());
      if (!vk) return null;
      return encryptJournalProse({
        vkJournal: vk,
        text: msg.plaintext,
        authorUserId: msg.authorUserId,
        entryDateIso: msg.entryDateIso,
        familyId: msg.familyId,
        entryId: msg.entryId,
      });
    }
    case "OPEN_JOURNAL": {
      const vk = state.journalKeys.get(msg.authorUserId.toLowerCase());
      if (!vk) return null;
      try {
        return await decryptJournalProse({
          vkJournal: vk,
          encryptedTextB64: msg.encryptedTextB64,
          authorUserId: msg.authorUserId,
          entryDateIso: msg.entryDateIso,
          familyId: msg.familyId,
          entryId: msg.entryId,
        });
      } catch {
        if (msg.entryId) {
          try {
            return await decryptJournalProse({
              vkJournal: vk,
              encryptedTextB64: msg.encryptedTextB64,
              authorUserId: msg.authorUserId,
              entryDateIso: msg.entryDateIso,
            });
          } catch {
            return null;
          }
        }
        return null;
      }
    }
    case "SEAL_GRANT": {
      if (typeof msg.clockSkewSec === "number" && Number.isFinite(msg.clockSkewSec)) {
        state.clockSkewSec = clampClockSkewSec(msg.clockSkewSec);
      }
      const bundle = state.bundles.get(msg.familyId.toLowerCase());
      if (!bundle || !state.epoch) return null;
      const scopedBundle: VaultKeyBundle = {
        familyId: bundle.familyId,
        keyEpoch: bundle.keyEpoch,
        dkStandard: bundle.dkStandard,
        dkPrivate: msg.includePrivate ? (bundle.dkPrivate ?? null) : null,
        privVaultSeed: msg.includeBlindSeeds ? (bundle.privVaultSeed ?? null) : null,
        // The private ingest seed never rides without the private key.
        privVaultPrivateSeed:
          msg.includeBlindSeeds && msg.includePrivate ? (bundle.privVaultPrivateSeed ?? null) : null,
        noPrivateKey: !bundle.dkPrivate,
      };
      const baseSec = msg.nowSec ?? Math.floor(Date.now() / 1000);
      const timestamp = Math.max(0, baseSec + state.clockSkewSec);
      try {
        return await sealVaultGrant({
          epoch: state.epoch,
          bundle: scopedBundle,
          bearerToken: msg.bearerToken,
          method: msg.method,
          path: msg.path,
          timestamp,
          pinnedIssuerPublicKey: state.pinnedIssuerPublicKey ?? undefined,
        });
      } catch {
        return null;
      }
    }
    case "OUTWARD_WRAP": {
      const b = state.bundles.get(msg.familyId.toLowerCase());
      const dk = msg.slot === 2 ? b?.dkPrivate : b?.dkStandard;
      if (!dk) return null;
      return wrapUnderFamilyKey({ dk, slot: msg.slot, secret: msg.secret, aad: msg.aad });
    }
    case "OUTWARD_UNWRAP": {
      const b = state.bundles.get(msg.familyId.toLowerCase());
      const dk = msg.value[0] === 2 ? b?.dkPrivate : b?.dkStandard;
      if (!dk) return null;
      try {
        return (await unwrapUnderFamilyKey({ dk, value: msg.value, aad: msg.aad })).secret;
      } catch {
        return null;
      }
    }
    case "VAULT_UNWRAP_XWING": {
      const b = state.bundles.get(msg.familyId.toLowerCase());
      if (!b?.privVaultSeed) return null;
      try {
        return await unwrapWithVaultSeed(b.privVaultSeed, msg.wrapped, msg.aad);
      } catch {
        return null;
      }
    }
    case "VAULT_PUBLIC_KEY": {
      const b = state.bundles.get(msg.familyId.toLowerCase());
      if (!b?.privVaultSeed) return null;
      return vaultPublicKeyFromSeed(b.privVaultSeed);
    }
    case "CLEAR": {
      clearAll();
      return true;
    }
  }
}

interface SharedWorkerGlobal {
  onconnect: ((event: MessageEvent) => void) | null;
}

const workerSelf = globalThis as unknown as SharedWorkerGlobal;
if (typeof workerSelf === "object" && "onconnect" in workerSelf) {
  workerSelf.onconnect = (connectEvent: MessageEvent) => {
    const port = connectEvent.ports[0];
    if (!port) return;
    port.onmessage = async (ev: MessageEvent<VaultWorkerRequest>) => {
      const req = ev.data;
      if (!req || typeof req.id !== "number") return;
      try {
        const result = await handleRequest(req);
        const resp: VaultWorkerResponse = { id: req.id, ok: true, result };
        port.postMessage(resp);
      } catch (err) {
        const resp: VaultWorkerResponse = {
          id: req.id,
          ok: false,
          error: err instanceof Error ? err.message : "vault worker error",
        };
        port.postMessage(resp);
      }
    };
    port.start?.();
  };
}
