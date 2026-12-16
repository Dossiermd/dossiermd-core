/**
 * The device half of the 72-hour recovery escrow (rules and copy: `lib/recoveryEscrow.ts`).
 *
 * The server design needs the device that STARTS a hold to keep, for the whole wait:
 *  - the X-Wing key seed whose public key went to `POST /auth/recovery-escrow/start`
 *    (`pub_client_rec`) — everything a release returns is sealed to it;
 *  - the email, the hold id and the login's id (the grant is bound to it) — to ask for the
 *    release and open its answer;
 *  - the release time — to say when, without asking.
 * Nothing else: no password, no reset token, no family key is stored. The seed is kept in this
 * browser's IndexedDB, encrypted under a NON-extractable AES-GCM key held in the same record (the
 * reload-custody pattern of `vaultCustody.ts`): page script can use it but never read its bytes.
 * Unlike the vault reload share it must outlive the browser session (the wait is 72 hours), so it
 * is deliberately NOT cleared by a sign-out's local-data wipe (`LOCAL_PHI_CLEARED_EVENT`): this
 * browser may be signed in to another account while it waits. It is removed when the recovery
 * finishes, when the server says the request has ended, or when the person forgets it here.
 *
 * Android `ui/RecoveryEscrow.kt` + its Keystore record and iOS `UI/RecoveryEscrow.swift` + its
 * Keychain record hold the same five fields.
 */
import { api, ApiError, verifyServerKeys } from "@/lib/api";
import { startOpaqueReset } from "@/lib/opaqueAccount";
import {
  pendingReleaseAt,
  RECOVERY_DEVICE_SEED_BYTES,
  RECOVERY_ESCROW_COPY,
  recoveryEscrowRefusal,
} from "@/lib/recoveryEscrow";
import type { Schemas } from "@/lib/schema";
import {
  b64uDecode,
  b64uEncode,
  concatBytes,
  unsealRecoveryGrant,
  unsealTier1FromRecoveryRelease,
  utf8Bytes,
  xwingKeygenDerand,
  zeroizeBytes,
} from "@/lib/tnoCrypto";

/** What the screens may read: everything but the seed. */
export interface RecoveryRequest {
  email: string;
  userId: string;
  holdId: string;
  /** Epoch seconds, from the recovery service. */
  releaseAt: number;
  /** Epoch milliseconds, this device's clock. */
  startedAt: number;
}

interface StoredRecord extends RecoveryRequest {
  v: 1;
  key: CryptoKey;
  iv: Uint8Array;
  sealedSeed: Uint8Array;
}

/** The two slots: `active`, a request the server confirmed (it has a hold id), and `draft`, the
 *  device key of a start whose answer has not come back. A start never writes over `active`
 *  until the server confirms the new hold, so an existing request survives a start that fails. */
export type RecoveryRecordSlot = "active" | "draft";

/** Where the record lives. IndexedDB in a browser; tests inject a memory store. */
export interface RecoveryRequestStore {
  read(slot: RecoveryRecordSlot): Promise<StoredRecord | null>;
  write(slot: RecoveryRecordSlot, record: StoredRecord): Promise<void>;
  remove(slot: RecoveryRecordSlot): Promise<void>;
}

/** A start whose outcome is unknown (no answer, a timeout, or anything but DossierMD's own 4xx
 *  refusal): the server may have opened a hold. Its device key is kept as the draft, so a retry
 *  (with this link, or a new one) starts with the same key. */
export class RecoveryStartUnconfirmed extends Error {
  readonly cause: unknown;
  constructor(cause: unknown) {
    super(RECOVERY_ESCROW_COPY.start_unconfirmed);
    this.name = "RecoveryStartUnconfirmed";
    this.cause = cause;
  }
}

/** Storage this browser can't offer: nothing is started. */
export class RecoveryStorageUnavailable extends Error {
  constructor() {
    super(RECOVERY_ESCROW_COPY.error_storage);
    this.name = "RecoveryStorageUnavailable";
  }
}

const DB_NAME = "dm-recovery-escrow-v1";
const DB_STORE = "request";
const SEED_AAD = utf8Bytes("dm-recovery-device-seed-v1");

function openDb(): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    if (typeof indexedDB === "undefined") { reject(new RecoveryStorageUnavailable()); return; }
    try {
      const req = indexedDB.open(DB_NAME, 1);
      req.onupgradeneeded = () => {
        if (!req.result.objectStoreNames.contains(DB_STORE)) req.result.createObjectStore(DB_STORE);
      };
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => reject(new RecoveryStorageUnavailable());
    } catch {
      reject(new RecoveryStorageUnavailable());
    }
  });
}

function txn<T>(mode: IDBTransactionMode, run: (store: IDBObjectStore) => IDBRequest<T> | void): Promise<T | undefined> {
  return openDb().then((db) => new Promise<T | undefined>((resolve, reject) => {
    try {
      const tx = db.transaction(DB_STORE, mode);
      const req = run(tx.objectStore(DB_STORE));
      tx.oncomplete = () => { db.close(); resolve(req ? req.result : undefined); };
      tx.onerror = () => { db.close(); reject(new RecoveryStorageUnavailable()); };
      tx.onabort = () => { db.close(); reject(new RecoveryStorageUnavailable()); };
    } catch {
      db.close();
      reject(new RecoveryStorageUnavailable());
    }
  }));
}

const indexedDbStore: RecoveryRequestStore = {
  read: async (slot) => {
    try {
      const got = await txn<StoredRecord | undefined>("readonly", (s) => s.get(slot));
      return got && got.v === 1 ? got : null;
    } catch {
      return null;
    }
  },
  write: async (slot, record) => { await txn("readwrite", (s) => { s.put(record, slot); }); },
  remove: async (slot) => {
    try { await txn("readwrite", (s) => { s.delete(slot); }); } catch { /* nothing kept */ }
  },
};

let store: RecoveryRequestStore = indexedDbStore;

/** Tests only: replace the IndexedDB store (jsdom has none). `null` restores it. */
export function setRecoveryRequestStoreForTests(next: RecoveryRequestStore | null): void {
  store = next ?? indexedDbStore;
}

/** A store that keeps the record in memory (tests and stories). */
export function memoryRecoveryRequestStore(): RecoveryRequestStore {
  const kept = new Map<RecoveryRecordSlot, StoredRecord>();
  return {
    read: async (slot) => kept.get(slot) ?? null,
    write: async (slot, record) => { kept.set(slot, record); },
    remove: async (slot) => { kept.delete(slot); },
  };
}

const ab = (u8: Uint8Array): ArrayBuffer => {
  const copy = new Uint8Array(u8.byteLength);
  copy.set(u8);
  return copy.buffer;
};

function publicPart(record: StoredRecord): RecoveryRequest {
  return {
    email: record.email,
    userId: record.userId,
    holdId: record.holdId,
    releaseAt: record.releaseAt,
    startedAt: record.startedAt,
  };
}

/** The request waiting on this device, if any. Never throws. */
export async function loadRecoveryRequest(): Promise<RecoveryRequest | null> {
  const record = await store.read("active");
  return record && record.holdId ? publicPart(record) : null;
}

/** Whether a start's answer never came back (its device key is kept as the draft). Never throws. */
export async function hasUnconfirmedRecoveryStart(): Promise<boolean> {
  return (await store.read("draft")) !== null;
}

/** Remove the request from this device. It does NOT cancel it on the server. */
export async function forgetRecoveryRequest(): Promise<void> {
  await store.remove("active");
}

/** DossierMD's own answer that the start was refused: nothing was opened, so the draft goes. */
function definiteRefusal(err: unknown): boolean {
  return err instanceof ApiError && err.isApiResponse && err.status >= 400 && err.status < 500;
}

async function openSeed(record: StoredRecord): Promise<Uint8Array> {
  try {
    const plain = await crypto.subtle.decrypt(
      { name: "AES-GCM", iv: ab(record.iv), additionalData: ab(SEED_AAD) },
      record.key,
      ab(record.sealedSeed),
    );
    const seed = new Uint8Array(plain);
    if (seed.length !== RECOVERY_DEVICE_SEED_BYTES) throw new Error("bad seed");
    return seed;
  } catch {
    throw new Error(RECOVERY_ESCROW_COPY.error_device_key);
  }
}

/**
 * Start a 72-hour recovery from an opened reset link: make a device key (or reuse the draft's,
 * when an earlier start for this address got no answer), keep it here as the DRAFT, and ask the
 * server to open a hold for its public half. The draft is written BEFORE the request (so a browser
 * that can't keep it starts nothing); a request already waiting here is replaced only once the
 * server confirms the new hold (201), as the server replaces the earlier hold then too. DossierMD's
 * own refusal (a JSON 4xx) drops the draft; any other failure keeps it and throws
 * `RecoveryStartUnconfirmed`. The reset link is spent by a successful start.
 */
export async function startRecoveryEscrow(params: { email: string; resetToken: string; now?: () => number }): Promise<RecoveryRequest> {
  const now = params.now ?? Date.now;
  const email = params.email.trim().toLowerCase();
  const kept = await store.read("draft");
  let draft: StoredRecord | null = null;
  let seed: Uint8Array | null = null;
  if (kept && kept.email === email) {
    try {
      seed = await openSeed(kept);
      draft = kept;
    } catch {
      seed = null;
    }
  }
  if (!seed) seed = crypto.getRandomValues(new Uint8Array(RECOVERY_DEVICE_SEED_BYTES));
  const keypair = xwingKeygenDerand(seed);
  try {
    if (!draft) {
      const key = await crypto.subtle.generateKey({ name: "AES-GCM", length: 256 }, false, ["encrypt", "decrypt"]);
      const iv = crypto.getRandomValues(new Uint8Array(12));
      const sealedSeed = new Uint8Array(
        await crypto.subtle.encrypt({ name: "AES-GCM", iv: ab(iv), additionalData: ab(SEED_AAD) }, key, ab(seed)),
      );
      draft = { v: 1, email, userId: "", holdId: "", releaseAt: 0, startedAt: now(), key, iv, sealedSeed };
      try {
        await store.write("draft", draft);
      } catch {
        throw new RecoveryStorageUnavailable();
      }
    }
    let out: Schemas["RecoveryEscrowStartOut"];
    try {
      out = await api.recoveryEscrowStart({
        email,
        pub_client_rec: b64uEncode(keypair.publicKey),
        reset_token: params.resetToken,
      });
    } catch (err) {
      if (definiteRefusal(err)) {
        await store.remove("draft");
        throw err;
      }
      throw new RecoveryStartUnconfirmed(err);
    }
    const record: StoredRecord = { ...draft, userId: String(out.user_id), holdId: out.hold_id, releaseAt: out.release_at, startedAt: now() };
    try {
      await store.write("active", record);
    } catch {
      // The hold exists but this device can't keep its key: it can never finish here. Say so;
      // the owner's notice carries the cancel link.
      throw new RecoveryStorageUnavailable();
    }
    await store.remove("draft");
    return publicPart(record);
  } finally {
    zeroizeBytes(seed);
    zeroizeBytes(keypair.seed);
    zeroizeBytes(keypair.dkM);
    zeroizeBytes(keypair.skX);
  }
}

/** The answer of asking whether the request can be released yet. */
export type RecoveryCheck =
  | { state: "waiting"; releaseAt: number }
  | { state: "ready" }
  | { state: "closed" };

/**
 * Ask the server about the request without finishing it. Before the release time this answers
 * 425 and changes nothing; a request that ended answers `closed` and is forgotten here. Called
 * only while this device's clock says the wait is still running: once it has run out, the
 * release is asked for only by `finishRecoveryEscrow`, because a release starts the grant's
 * one-hour clock. Other failures throw (the caller shows them).
 */
export async function checkRecoveryEscrow(request: RecoveryRequest): Promise<RecoveryCheck> {
  try {
    await api.recoveryEscrowRelease({ email: request.email, hold_id: request.holdId });
    // Released already (this device's clock was behind). Its grant now runs for an hour.
    return { state: "ready" };
  } catch (err) {
    if (err instanceof ApiError && err.isApiResponse) {
      const refusal = recoveryEscrowRefusal(err.status, err.detail);
      if (refusal?.outcome === "wait") {
        const at = pendingReleaseAt(err.detail) ?? request.releaseAt;
        if (at !== request.releaseAt) await updateReleaseAt(at);
        return { state: "waiting", releaseAt: at };
      }
      if (refusal?.outcome === "closed") {
        await store.remove("active");
        return { state: "closed" };
      }
    }
    throw err;
  }
}

async function updateReleaseAt(releaseAt: number): Promise<void> {
  const record = await store.read("active");
  if (record) await store.write("active", { ...record, releaseAt });
}

/**
 * Finish: confirm this server's keys against the pins (`verifyServerKeys`: before the release, as
 * a release starts the grant's one-hour clock), ask for the release, open the grant and each family's keys with this device's key,
 * build a new credential for `newPassword` in this browser (`startOpaqueReset`, which sends no
 * password) and install it with the released keys. The new password applies at once: every
 * device is signed out and passkeys are removed. On success the request is forgotten here; on a
 * refusal that ends the request (`closed`) too. Anything else keeps it, so a retry within the
 * grant's hour gets the same grant back.
 */
export async function finishRecoveryEscrow(params: { newPassword: string }): Promise<Schemas["OpaqueResetOut"]> {
  const record = await store.read("active");
  if (!record || !record.holdId) throw new Error(RECOVERY_ESCROW_COPY.none_title);
  await verifyServerKeys();
  const seed = await openSeed(record);
  const keypair = xwingKeygenDerand(seed);
  const bundles = new Map<string, Uint8Array>();
  try {
    let released: Schemas["RecoveryEscrowReleaseOut"];
    try {
      released = await api.recoveryEscrowRelease({ email: record.email, hold_id: record.holdId });
    } catch (err) {
      await forgetIfClosed(err);
      throw err;
    }
    let grant: string;
    try {
      grant = await unsealRecoveryGrant({
        clientRecKeypair: keypair,
        userId: record.userId,
        holdId: record.holdId,
        sealedGrant: b64uDecode(released.sealed_recovery_grant),
      });
      for (const family of released.families) {
        const opened = await unsealTier1FromRecoveryRelease({
          clientRecKeypair: keypair,
          familyId: String(family.family_id),
          holdId: record.holdId,
          sealedBundle: b64uDecode(family.sealed_bundle),
        });
        bundles.set(String(family.family_id), concatBytes(opened.dkStandard, opened.privVaultSeed));
        zeroizeBytes(opened.dkStandard);
        zeroizeBytes(opened.privVaultSeed);
      }
    } catch {
      throw new Error(RECOVERY_ESCROW_COPY.error_device_key);
    }
    const ceremony = await startOpaqueReset({
      email: record.email,
      authority: { recovery_grant: grant },
      newPassword: params.newPassword,
    }).catch(async (err: unknown) => { await forgetIfClosed(err); throw err; });
    try {
      const out = await ceremony.finish(bundles);
      await store.remove("active");
      return out;
    } catch (err) {
      ceremony.discard();
      await forgetIfClosed(err);
      throw err;
    }
  } finally {
    zeroizeBytes(seed);
    zeroizeBytes(keypair.seed);
    zeroizeBytes(keypair.dkM);
    zeroizeBytes(keypair.skX);
    for (const bundle of bundles.values()) zeroizeBytes(bundle);
  }
}

async function forgetIfClosed(err: unknown): Promise<void> {
  if (err instanceof ApiError && err.isApiResponse && recoveryEscrowRefusal(err.status, err.detail)?.outcome === "closed") {
    await store.remove("active");
  }
}
