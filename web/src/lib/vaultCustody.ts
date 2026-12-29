/**
 * TNO v3 Browser Vault Custody (`SharedWorker` RAM + 2-of-2 `F5` reload shares + OPAQUE ceremonies).
 *
 * Security invariants:
 * 1. Raw `MUK` is zeroized immediately after unwrapping `wrapped_user_keys` and `family_keys`.
 * 2. Active `VaultKeyBundle`s live in `SharedWorker` RAM (or in-tab RAM fallback when `SharedWorker`
 *    is unavailable, e.g. Safari/iOS WebKit).
 * 3. Surviving `F5` page reloads without re-prompting for the password uses a 2-of-2 split:
 *    - Share A (`K_Reload`): random 32-byte key in `sessionStorage` (`VAULT_RELOAD_SESSION_KEY`),
 *      automatically destroyed by the browser when the tab closes and registered in `LOCAL_PHI_KEYS`.
 *    - Share B (`K_IDB`): non-extractable (`extractable: false`) WebCrypto AES-GCM-256 `CryptoKey`
 *      stored in IndexedDB alongside the doubly wrapped bundle ciphertext.
 *    Neither `sessionStorage` alone nor IndexedDB alone can reconstruct any vault key.
 * 4. Every sign-out / session boundary (`BROWSER_BOUNDARY_EVENT`, `LOCAL_PHI_CLEARED_EVENT`,
 *    `SESSION_ENDED_EVENT`) immediately wipes RAM, `sessionStorage`, and IndexedDB.
 */

import tnoPinsJson from "../../../shared/tno-pins.json" with { type: "json" };
import type { Schemas } from "./schema";
import {
  b64uDecode,
  b64uEncode,
  bytesToHex,
  concatBytes,
  constantTimeEqual,
  decryptJournalProse,
  deriveFallbackVkJournal,
  ed25519PublicKeyFromSeed,
  ed25519Sign,
  ed25519Verify,
  encryptJournalProse,
  type OpenedJournal,
  familyKeyWrapAad,
  familyKeyWrapSignedMessage,
  opaqueClientFinishLogin,
  opaqueClientFinishRegistration,
  opaqueClientStartLogin,
  oprfBlind,
  sealTier1ToRecovery,
  sealVaultGrant,
  serverKeyFingerprint,
  sha256,
  unsealTier1FromRecoveryRelease,
  unwrapKeyFromXwing,
  unwrapUserPrivateBundle,
  unwrapVkJournal,
  utf8Bytes,
  verifyGrantEpoch,
  wrapKeyToXwing,
  wrapUserPrivateBundle,
  wrapVaultToRecoveryKey,
  wrapVkJournal,
  xwingKeygenDerand,
  vaultPublicKeyFromSeed,
  zeroizeBytes,
  type OpaqueClientLoginState,
  type OpaqueKsf,
  type SignedGrantEpochWire,
  type VaultKeyBundle,
  type XWingKeyPair,
} from "./tnoCrypto";
import type { VaultWorkerRequest, VaultWorkerResponse } from "../workers/vaultSharedWorker";
import { commitPrivate, commitStandard } from "./keyCommitment";
import { privateKeyArrived } from "./privateOmitted";
import { unwrapUnderFamilyKey, unwrapWithVaultSeed, wrapUnderFamilyKey } from "./outwardSeal";
import { SERVER_KEY_PROMPT, type ServerKeyPromptReason } from "./outwardSharing";

/** `sessionStorage` key holding Share A (`K_Reload`); registered in `LOCAL_PHI_KEYS` in `api.ts`. */
export const VAULT_RELOAD_SESSION_KEY = "dm-tno-reload-share-v1";
/** `unreadableFamilyKeys`, kept beside the reload share: a reload keeps the other families open. */
const UNREADABLE_FAMILIES_SESSION_KEY = "dm-unreadable-families-v1";
export const VAULT_LOCKED_EVENT = "dm-vault-locked";
export const SERVER_PIN_STORAGE_PREFIX = "dm:tno:server_pin:v1:";
export const SERVER_KEY_MISMATCH_MESSAGE =
  "For your safety, DossierMD stopped: it couldn't confirm that this is the right server, so it won't send your keys. Don't try to work around this. Contact the people who run your DossierMD service.";
/** The pin check could not be completed (no answer, or an unusable one). Twin: iOS
 *  `MainViewModel.serverKeysUnverified`; keep the string identical. */
export const SERVER_KEYS_UNVERIFIED_MESSAGE = "Couldn't check that this is the right DossierMD server. Try again.";
/** The sign-in succeeded but the keys could not be unlocked here. Twin: Android
 *  `VAULT_UNLOCK_FAILED` ↔ iOS `MainViewModel.vaultUnlockFailedCopy`; keep the string identical. */
export const VAULT_UNLOCK_FAILED_MESSAGE =
  "Couldn't unlock your encryption keys on this device. Sign in again.";
export const SERVER_KEY_NOT_CONFIRMED_MESSAGE = "Server security key fingerprint was not confirmed.";
export const JOURNAL_KEY_LOCKED_MESSAGE = "Unlock your vault before saving private diary notes.";
/** `localStorage` key naming the login whose session the OPAQUE flow opened; registered in
 *  `LOCAL_PHI_KEYS` in `api.ts`, so every session boundary removes it. */
export const OPAQUE_SESSION_KEY = "dm-tno-opaque-session-v1";
/** Set only when THIS tab signed in to the public demo (`api.demoSession`); removed at every
 *  session boundary. The server's word that an account is a demo never counts. */
export const DEMO_SESSION_KEY = "dm-tno-demo-session-v1";

/** One host's entry in `shared/tno-pins.json`. The `*_backup_*` lists are further accepted
 *  values, so a server key can be rotated without locking clients out. */
export interface HostedServerPin {
  issuer_ed25519_b64u: string | null;
  recovery_xwing_sha256_hex: string | null;
  issuer_ed25519_backup_b64u?: string[] | null;
  recovery_xwing_sha256_backup_hex?: string[] | null;
}

export interface StoredServerPin {
  issuer_pk: string;
  recovery_sha256: string | null;
}

export interface ServerKeyConfirmRequest {
  origin: string;
  issuerPublicKeyB64: string;
  recoverySha256Hex: string | null;
  fingerprint: string | null;
  /** Decision D (ADR-0061): why the prompt is shown. Defaults to `first_use`. */
  reason?: ServerKeyPromptReason;
}

/** The server-key prompt's title and body for its reason (twin: Android `ui/AuthScreens.kt`,
 *  iOS `MainViewModel.serverKeyPromptMessage`; strings pinned in `outward_sharing_v1.json`). */
export function serverKeyPromptCopy(
  reason: ServerKeyPromptReason | undefined,
  origin: string,
): { title: string; body: string } {
  const template = reason === "recovery_key_added" ? SERVER_KEY_PROMPT.recovery_key_added : SERVER_KEY_PROMPT.first_use;
  return { title: SERVER_KEY_PROMPT.title, body: template.replace("{origin}", origin) };
}

export type ServerKeyConfirmHandler = (
  req: ServerKeyConfirmRequest,
) => Promise<boolean> | boolean;

const HOSTED_PINS: Record<string, HostedServerPin> =
  (tnoPinsJson as { hosts?: Record<string, HostedServerPin> }).hosts ?? {};

let serverKeyConfirmHandler: ServerKeyConfirmHandler | null = null;

export function setServerKeyConfirmHandler(handler: ServerKeyConfirmHandler | null): void {
  serverKeyConfirmHandler = handler;
}

const IDB_NAME = "dm-tno-custody-v1";
const IDB_STORE = "reload_vault";
const IDB_RECORD_ID = "active";
const PENDING_TWOFA_MUK_TTL_MS = 5 * 60_000;

const FAMILY_PATH_RE = /^\/(?:families|units)\/([0-9a-fA-F-]{36})(?:\/|$|\?)/;

export function familyIdFromApiPath(path: string): string | null {
  const m = FAMILY_PATH_RE.exec(path);
  return m ? m[1].toLowerCase() : null;
}

// --- In-memory fallback + SharedWorker bridge --------------------------------
let fallbackEpoch: SignedGrantEpochWire | null = null;
let fallbackClockSkewSec = 0;
const fallbackBundles = new Map<string, VaultKeyBundle>();
/** Client-only `0x04` journal keys (`VK_Journal`), keyed by lowercase `userId`. NEVER enters `X-Vault-Grant`. */
const fallbackJournalKeys = new Map<string, Uint8Array>();

let opaqueSessionUserId: string | null = null;

/** Raised whenever the set of families waiting for a key changes. */
export const FAMILY_KEYS_CHANGED_EVENT = "dm-family-keys-changed";
/** Families this login belongs to but holds no usable key for (`awaiting_family_key`): family id
 *  → key epoch. Ids and epochs only, never key material. Twin: Android/iOS pending family keys. */
const pendingFamilyKeys = new Map<string, number>();
/** Families whose key was shared with this login but could not be opened here (`unlockFromVaultKeys`):
 *  lowercase family id → the key epoch that didn't open. The login's other families stay open. */
const unreadableFamilyKeys = new Map<string, number>();

function publishFamilyKeyStates(pending: Map<string, number>, unreadable: Map<string, number>): void {
  try {
    sessionStorage.setItem(UNREADABLE_FAMILIES_SESSION_KEY, JSON.stringify(Array.from(unreadable)));
  } catch {
    /* blocked storage: a reload asks for the password once more */
  }
  const same = pending.size === pendingFamilyKeys.size && unreadable.size === unreadableFamilyKeys.size &&
    Array.from(pending).every(([k, v]) => pendingFamilyKeys.get(k) === v) &&
    Array.from(unreadable).every(([k, v]) => unreadableFamilyKeys.get(k) === v);
  if (same) return;
  pendingFamilyKeys.clear();
  for (const [k, v] of pending) pendingFamilyKeys.set(k, v);
  unreadableFamilyKeys.clear();
  for (const [k, v] of unreadable) unreadableFamilyKeys.set(k, v);
  if (typeof window !== "undefined") window.dispatchEvent(new Event(FAMILY_KEYS_CHANGED_EVENT));
}

function restoreUnreadableFamilies(): void {
  try {
    const saved = JSON.parse(sessionStorage.getItem(UNREADABLE_FAMILIES_SESSION_KEY) ?? "[]") as [string, number][];
    if (saved.length > 0) publishFamilyKeyStates(new Map(pendingFamilyKeys), new Map(saved));
  } catch {
    /* as above */
  }
}

/** Keys of `epoch` are here, or are what the server asks for now: a copy that didn't open before
 *  says nothing about them. Twins: Android/iOS `VaultUnlockPrompt.held` and `raise`. */
function forgetUnreadable(familyId: string, stillUnreadable: (epoch: number) => boolean): void {
  const id = familyId.toLowerCase();
  const epoch = unreadableFamilyKeys.get(id);
  if (epoch === undefined || stillUnreadable(epoch)) return;
  const left = new Map(unreadableFamilyKeys);
  left.delete(id);
  publishFamilyKeyStates(new Map(pendingFamilyKeys), left);
}

/** The server named `needed` as the family's current key epoch (428 `vault_key_epoch_mismatch`). */
export function noteNeededKeyEpoch(familyId: string, needed: number): void {
  forgetUnreadable(familyId, (epoch) => epoch >= needed);
}

/** Another tab may have opened the family since: the keys are shared, the note about them is not. */
export async function recheckUnreadableFamily(familyId: string): Promise<void> {
  const held = await heldKeyEpoch(familyId);
  if (held !== null) forgetUnreadable(familyId, (epoch) => epoch > held);
}

/** Record what a `GET /auth/vault-keys` answer says about families still waiting for their key.
 *  A family the answer seals no key for, or a newer one, is not "unreadable" any more. */
export function notePendingFamilyKeys(
  vaultKeys: Pick<Schemas["VaultKeysOut"], "pending_family_keys"> & Partial<Pick<Schemas["VaultKeysOut"], "family_keys">>,
): void {
  const next = new Map<string, number>();
  for (const p of vaultKeys.pending_family_keys ?? []) {
    if (p.code === "awaiting_family_key") next.set(p.family_id.toLowerCase(), p.key_epoch);
  }
  const sealed = vaultKeys.family_keys && new Map(vaultKeys.family_keys.map((k) => [k.family_id.toLowerCase(), k.key_epoch]));
  const unreadable = Array.from(unreadableFamilyKeys)
    .filter(([id, epoch]) => !next.has(id) && (!sealed || (sealed.get(id) ?? Infinity) <= epoch));
  publishFamilyKeyStates(next, new Map(unreadable));
}

/** Why `familyId` has no usable key here, or null: `waiting` for an owner to share it, or
 *  `unreadable`, when the copy sealed to this login does not open. */
export function familyKeyState(familyId: string | null | undefined): "waiting" | "unreadable" | null {
  if (!familyId) return null;
  if (isAwaitingFamilyKey(familyId)) return "waiting";
  return unreadableFamilyKeys.has(familyId.toLowerCase()) ? "unreadable" : null;
}

/** Whether `familyId` is waiting for an owner to share its key with this login. A waiting family
 *  is not a locked vault: no password can open it, so no unlock prompt is raised for it. */
export function isAwaitingFamilyKey(familyId: string | null | undefined): boolean {
  return !!familyId && pendingFamilyKeys.has(familyId.toLowerCase());
}

export function subscribeFamilyKeys(listener: () => void): () => void {
  if (typeof window === "undefined") return () => undefined;
  window.addEventListener(FAMILY_KEYS_CHANGED_EVENT, listener);
  return () => window.removeEventListener(FAMILY_KEYS_CHANGED_EVENT, listener);
}

let pendingTwofaMuk: Uint8Array | null = null;
let pendingTwofaChallenge: string | null = null;
let pendingTwofaExpiresAt = 0;
/** The challenge whose pending key ran out its five minutes (not one cleared on purpose). */
let lapsedTwofaChallenge: string | null = null;
let pendingTwofaTimer: ReturnType<typeof setTimeout> | null = null;

export function clearPendingTwofaMuk(): void {
  if (pendingTwofaTimer !== null) {
    clearTimeout(pendingTwofaTimer);
    pendingTwofaTimer = null;
  }
  if (pendingTwofaMuk) {
    zeroizeBytes(pendingTwofaMuk);
    pendingTwofaMuk = null;
  }
  pendingTwofaChallenge = null;
  lapsedTwofaChallenge = null;
}

export function stashPendingTwofaMuk(
  muk: Uint8Array,
  challenge: string,
  expiresAtMs: number = Date.now() + PENDING_TWOFA_MUK_TTL_MS,
): void {
  clearPendingTwofaMuk();
  if (!challenge || expiresAtMs <= Date.now()) return;
  pendingTwofaMuk = new Uint8Array(muk);
  pendingTwofaChallenge = challenge;
  pendingTwofaExpiresAt = expiresAtMs;
  pendingTwofaTimer = setTimeout(() => {
    clearPendingTwofaMuk();
    lapsedTwofaChallenge = challenge;
  }, expiresAtMs - Date.now());
}

export function consumePendingTwofaMuk(challenge: string): Uint8Array | null {
  if (!pendingTwofaMuk || !challenge || pendingTwofaChallenge !== challenge) {
    clearPendingTwofaMuk();
    return null;
  }
  if (pendingTwofaTimer !== null) {
    clearTimeout(pendingTwofaTimer);
    pendingTwofaTimer = null;
  }
  const out = pendingTwofaMuk;
  pendingTwofaMuk = null;
  pendingTwofaChallenge = null;
  return out;
}

/**
 * Run one second-factor round while holding that challenge's pending key out of the wipeable
 * slot. The round's own POST starts a sign-in, and every sign-in begins with a session boundary
 * that wipes custody: left in the slot, the key was destroyed by the request that was about to
 * need it, and the vault stayed locked after every two-factor sign-in.
 *
 * A round that fails (a wrong code) puts the key back under its ORIGINAL deadline, so a retry
 * never extends the five minutes. `muk` is null when the challenge has no pending key: `lapsed`
 * says it had one that ran out (before or during the round), as opposed to never having one.
 * The caller owns (and zeroizes) a returned key.
 */
export async function withPendingTwofaMuk<T>(
  challenge: string,
  round: () => Promise<T>,
  /** Aborted once the person has left the page: the key is then destroyed, never put back. */
  signal?: AbortSignal,
): Promise<{ result: T; muk: Uint8Array | null; lapsed: boolean }> {
  const lapsedBefore = Boolean(challenge) && lapsedTwofaChallenge === challenge;
  const expiresAt = pendingTwofaExpiresAt;
  const muk = consumePendingTwofaMuk(challenge);
  let result: T;
  try {
    result = await round();
  } catch (err) {
    if (muk) {
      if (!signal?.aborted) {
        stashPendingTwofaMuk(muk, challenge, expiresAt);
        if (Date.now() >= expiresAt) lapsedTwofaChallenge = challenge;
      }
      zeroizeBytes(muk);
    } else if (lapsedBefore) {
      lapsedTwofaChallenge = challenge;
    }
    throw err;
  }
  if (muk && Date.now() >= expiresAt) {
    zeroizeBytes(muk);
    return { result, muk: null, lapsed: true };
  }
  return { result, muk, lapsed: !muk && lapsedBefore };
}

function resolveOrigin(origin?: string): string {
  if (origin && origin.trim()) return origin.trim();
  if (typeof window !== "undefined" && window.location?.origin) {
    return window.location.origin;
  }
  return "http://localhost";
}

function hostnameForOrigin(origin: string): string {
  try {
    return new URL(origin).hostname.toLowerCase();
  } catch {
    return "";
  }
}

export function serverPinStorageKey(origin?: string): string {
  return `${SERVER_PIN_STORAGE_PREFIX}${resolveOrigin(origin)}`;
}

function getHostedPin(
  origin?: string,
  hostedPinsOverride?: Record<string, HostedServerPin>,
): HostedServerPin | null {
  const host = hostnameForOrigin(resolveOrigin(origin));
  const table = hostedPinsOverride ?? HOSTED_PINS;
  return host && Object.prototype.hasOwnProperty.call(table, host) ? table[host] : null;
}

function pinValues(primary: unknown, backups: unknown): string[] {
  return [primary, ...(Array.isArray(backups) ? backups : [])]
    .filter((v): v is string => typeof v === "string" && v.trim().length > 0)
    .map((v) => v.trim());
}

/** A host entry that names an issuer key (primary or backup). Such a host never falls back to
 *  first-use confirmation: a value that does not decode simply matches nothing. */
function isPopulatedHostedPin(pin: HostedServerPin | null): pin is HostedServerPin {
  return pin !== null && pinValues(pin.issuer_ed25519_b64u, pin.issuer_ed25519_backup_b64u).length > 0;
}

/** Every issuer key the host entry accepts: the primary, then the backups. */
function hostedIssuerKeys(pin: HostedServerPin): Uint8Array[] {
  const keys: Uint8Array[] = [];
  for (const value of pinValues(pin.issuer_ed25519_b64u, pin.issuer_ed25519_backup_b64u)) {
    try {
      const decoded = b64uDecode(value);
      if (decoded.length === 32) keys.push(decoded);
    } catch {
      /* an undecodable pin accepts nothing */
    }
  }
  return keys;
}

/** Every recovery-key hash the host entry accepts. Empty means the host has NO pinned recovery
 *  key, and then no recovery key is accepted for it at all (`verifyPinnedRecoveryKey`). */
function hostedRecoveryHashes(pin: HostedServerPin): string[] {
  return pinValues(pin.recovery_xwing_sha256_hex, pin.recovery_xwing_sha256_backup_hex).map((v) =>
    v.toLowerCase(),
  );
}

export function readStoredServerPin(origin?: string): StoredServerPin | null {
  try {
    if (typeof localStorage === "undefined") return null;
    const raw = localStorage.getItem(serverPinStorageKey(origin));
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Partial<StoredServerPin> | null;
    if (!parsed || typeof parsed.issuer_pk !== "string" || !parsed.issuer_pk) return null;
    const decoded = b64uDecode(parsed.issuer_pk);
    if (decoded.length !== 32) return null;
    const recoverySha =
      typeof parsed.recovery_sha256 === "string" && parsed.recovery_sha256.trim()
        ? parsed.recovery_sha256.trim().toLowerCase()
        : null;
    return { issuer_pk: parsed.issuer_pk, recovery_sha256: recoverySha };
  } catch {
    return null;
  }
}

function writeStoredServerPin(pin: StoredServerPin, origin?: string): void {
  try {
    if (typeof localStorage !== "undefined") {
      localStorage.setItem(serverPinStorageKey(origin), JSON.stringify(pin));
    }
  } catch {
    /* ignore blocked storage */
  }
}

/** The issuer keys pinned for this origin: the bundled host entry's (primary and backups) when
 *  it names any, else the confirmed first-use pin. A bundled entry is never mixed with a
 *  first-use pin. */
function pinnedIssuerKeys(
  origin?: string,
  hostedPinsOverride?: Record<string, HostedServerPin>,
): Uint8Array[] {
  const hosted = getHostedPin(origin, hostedPinsOverride);
  if (isPopulatedHostedPin(hosted)) return hostedIssuerKeys(hosted);
  const stored = readStoredServerPin(origin);
  return stored ? [b64uDecode(stored.issuer_pk)] : [];
}

export function readPinnedIssuerPublicKey(
  origin?: string,
  hostedPinsOverride?: Record<string, HostedServerPin>,
): Uint8Array | null {
  return pinnedIssuerKeys(origin, hostedPinsOverride)[0] ?? null;
}

export async function ensureServerKeysPinned(params: {
  epoch: SignedGrantEpochWire;
  pubRecovery?: Uint8Array | string | null;
  origin?: string;
  requireConfirmation?: boolean;
  hostedPinsOverride?: Record<string, HostedServerPin>;
  nowSec?: number;
}): Promise<{ issuerPk: Uint8Array; recoverySha256: string | null }> {
  const origin = resolveOrigin(params.origin);
  const issuerPk = b64uDecode(params.epoch.issuer_public_key);
  if (issuerPk.length !== 32) {
    throw new Error("invalid grant epoch issuer key length");
  }
  const pubRecoveryBytes =
    params.pubRecovery instanceof Uint8Array
      ? params.pubRecovery
      : typeof params.pubRecovery === "string" && params.pubRecovery.trim()
        ? b64uDecode(params.pubRecovery.trim())
        : null;
  const recoverySha256 = pubRecoveryBytes ? bytesToHex(await sha256(pubRecoveryBytes)) : null;
  const nowSec = params.nowSec ?? Math.floor(Date.now() / 1000) + fallbackClockSkewSec;
  // A first-seen key (or a recovery key added to a stored pin) is never accepted silently: with
  // no confirmation handler installed, the default refuses. A changed key is refused outright.
  const requireConfirmation = params.requireConfirmation ?? true;

  const hosted = getHostedPin(origin, params.hostedPinsOverride);
  if (isPopulatedHostedPin(hosted)) {
    const pinnedIssuer = hostedIssuerKeys(hosted).find((key) => constantTimeEqual(issuerPk, key));
    if (!pinnedIssuer) {
      throw new Error(SERVER_KEY_MISMATCH_MESSAGE);
    }
    const recoveryHashes = hostedRecoveryHashes(hosted);
    if (recoverySha256 && recoveryHashes.length > 0 && !recoveryHashes.includes(recoverySha256)) {
      throw new Error(SERVER_KEY_MISMATCH_MESSAGE);
    }
    await verifyGrantEpoch(params.epoch, pinnedIssuer, nowSec);
    // With no pinned recovery hash the offered recovery key is not authenticated: it is
    // reported as absent here, and `verifyPinnedRecoveryKey` refuses to seal anything to it.
    return { issuerPk, recoverySha256: recoveryHashes.length > 0 ? recoverySha256 : null };
  }

  const stored = readStoredServerPin(origin);
  if (stored) {
    const pinnedIssuer = b64uDecode(stored.issuer_pk);
    if (!constantTimeEqual(issuerPk, pinnedIssuer)) {
      throw new Error(SERVER_KEY_MISMATCH_MESSAGE);
    }
    if (
      recoverySha256 &&
      stored.recovery_sha256 &&
      stored.recovery_sha256.toLowerCase() !== recoverySha256
    ) {
      throw new Error(SERVER_KEY_MISMATCH_MESSAGE);
    }
    await verifyGrantEpoch(params.epoch, pinnedIssuer, nowSec);
    if (recoverySha256 && !stored.recovery_sha256) {
      const fp =
        pubRecoveryBytes && pubRecoveryBytes.length === 1216
          ? await serverKeyFingerprint(issuerPk, pubRecoveryBytes)
          : null;
      if (serverKeyConfirmHandler) {
        const confirmed = await serverKeyConfirmHandler({
          origin,
          issuerPublicKeyB64: params.epoch.issuer_public_key,
          recoverySha256Hex: recoverySha256,
          fingerprint: fp,
          reason: "recovery_key_added",
        });
        if (!confirmed) {
          throw new Error(SERVER_KEY_NOT_CONFIRMED_MESSAGE);
        }
      } else if (requireConfirmation) {
        throw new Error("Server security key confirmation is required before sending vault keys.");
      }
      refuseIfPinnedDifferentlySince(origin, issuerPk, recoverySha256);
      writeStoredServerPin(
        { issuer_pk: stored.issuer_pk, recovery_sha256: recoverySha256 },
        origin,
      );
    }
    return { issuerPk, recoverySha256: recoverySha256 ?? stored.recovery_sha256 };
  }

  // First time seeing this unpopulated/custom server: verify epoch first before prompting.
  await verifyGrantEpoch(params.epoch, undefined, nowSec);
  const fp =
    pubRecoveryBytes && pubRecoveryBytes.length === 1216
      ? await serverKeyFingerprint(issuerPk, pubRecoveryBytes)
      : null;
  if (serverKeyConfirmHandler) {
    const confirmed = await serverKeyConfirmHandler({
      origin,
      issuerPublicKeyB64: params.epoch.issuer_public_key,
      recoverySha256Hex: recoverySha256,
      fingerprint: fp,
      reason: "first_use",
    });
    if (!confirmed) {
      throw new Error(SERVER_KEY_NOT_CONFIRMED_MESSAGE);
    }
  } else if (requireConfirmation) {
    throw new Error("Server security key confirmation is required before sending vault keys.");
  }
  refuseIfPinnedDifferentlySince(origin, issuerPk, recoverySha256);
  // A concurrent confirmation may have pinned this issuer WITH its recovery key while this prompt
  // waited. An issuer-only confirmation never removes that hash (no pin downgrade).
  const since = readStoredServerPin(origin);
  const keptRecovery = recoverySha256 ?? since?.recovery_sha256 ?? null;
  if (!since || since.recovery_sha256 !== keptRecovery) {
    writeStoredServerPin(
      { issuer_pk: params.epoch.issuer_public_key, recovery_sha256: keptRecovery },
      origin,
    );
  }
  return { issuerPk, recoverySha256 };
}

/** The prompt is answered asynchronously, and a concurrent request for the same origin may have
 *  pinned a key in the meantime. A confirmed key that no longer matches that pin is a changed
 *  key: refused like one, never written over the pin. */
function refuseIfPinnedDifferentlySince(
  origin: string,
  issuerPk: Uint8Array,
  recoverySha256: string | null,
): void {
  const now = readStoredServerPin(origin);
  if (!now) return;
  if (
    !constantTimeEqual(issuerPk, b64uDecode(now.issuer_pk)) ||
    (recoverySha256 && now.recovery_sha256 && now.recovery_sha256.toLowerCase() !== recoverySha256)
  ) {
    throw new Error(SERVER_KEY_MISMATCH_MESSAGE);
  }
}

export async function verifyPinnedRecoveryKey(
  pubRecovery: Uint8Array,
  origin?: string,
  hostedPinsOverride?: Record<string, HostedServerPin>,
): Promise<void> {
  const actualHex = bytesToHex(await sha256(pubRecovery));
  const hosted = getHostedPin(origin, hostedPinsOverride);
  if (isPopulatedHostedPin(hosted)) {
    // Fails closed: a pinned host with no recovery hash at all (primary or backup) accepts no
    // recovery key. Twin: iOS `VaultCustody.verifyRecoveryKeyAgainstPin`.
    if (!hostedRecoveryHashes(hosted).includes(actualHex)) {
      throw new Error(SERVER_KEY_MISMATCH_MESSAGE);
    }
    return;
  }
  const stored = readStoredServerPin(origin);
  if (!stored || !stored.recovery_sha256) {
    throw new Error(
      "Server recovery key is not pinned. Confirm the server's security key fingerprint first.",
    );
  }
  if (stored.recovery_sha256.toLowerCase() !== actualHex) {
    throw new Error(SERVER_KEY_MISMATCH_MESSAGE);
  }
}

const WORKER_CALL_TIMEOUT_MS = 3_000;

class WorkerUnavailableError extends Error {}

let workerPort: MessagePort | null | false = null;
let nextMsgId = 1;
const pendingWorkerCalls = new Map<
  number,
  {
    resolve: (v: unknown) => void;
    reject: (e: Error) => void;
    timer: ReturnType<typeof setTimeout>;
  }
>();

function rejectAllPendingWorkerCalls(reason: string): void {
  workerPort = false;
  const entries = Array.from(pendingWorkerCalls.values());
  pendingWorkerCalls.clear();
  for (const waiter of entries) {
    clearTimeout(waiter.timer);
    waiter.reject(new WorkerUnavailableError(reason));
  }
}

function getWorkerPort(): MessagePort | null {
  if (workerPort === false) return null;
  if (workerPort !== null) return workerPort;
  if (typeof SharedWorker !== "function") {
    workerPort = false;
    return null;
  }
  try {
    const w = new SharedWorker(new URL("../workers/vaultSharedWorker.ts", import.meta.url), {
      type: "module",
      name: "dossiermd-vault-v3",
    });
    w.onerror = () => {
      rejectAllPendingWorkerCalls("SharedWorker failed");
    };
    const port = w.port;
    port.onmessage = (ev: MessageEvent<VaultWorkerResponse>) => {
      const msg = ev.data;
      if (!msg || typeof msg.id !== "number") return;
      const waiter = pendingWorkerCalls.get(msg.id);
      if (!waiter) return;
      pendingWorkerCalls.delete(msg.id);
      clearTimeout(waiter.timer);
      if (msg.ok) waiter.resolve(msg.result);
      else waiter.reject(new Error(msg.error));
    };
    port.onmessageerror = () => {
      rejectAllPendingWorkerCalls("SharedWorker message error");
    };
    port.start?.();
    workerPort = port;
    return port;
  } catch {
    workerPort = false;
    return null;
  }
}

type WorkerPayload = VaultWorkerRequest extends infer U
  ? U extends { id: number }
    ? Omit<U, "id">
    : never
  : never;

function callWorker<T>(payload: WorkerPayload): Promise<T | null> | null {
  const port = getWorkerPort();
  if (!port) return null;
  const id = nextMsgId++;
  return new Promise<T>((resolve, reject) => {
    const timer = setTimeout(() => {
      pendingWorkerCalls.delete(id);
      workerPort = false;
      reject(new WorkerUnavailableError("SharedWorker call timed out"));
    }, WORKER_CALL_TIMEOUT_MS);
    pendingWorkerCalls.set(id, {
      resolve: resolve as (v: unknown) => void,
      reject,
      timer,
    });
    try {
      port.postMessage({ ...payload, id });
    } catch {
      pendingWorkerCalls.delete(id);
      clearTimeout(timer);
      workerPort = false;
      reject(new WorkerUnavailableError("SharedWorker postMessage failed"));
    }
  }).catch((err: unknown) => {
    if (err instanceof WorkerUnavailableError) return null;
    throw err;
  });
}

export function wipeVaultBundle(b: VaultKeyBundle): void {
  zeroizeBytes(b.dkStandard);
  zeroizeBytes(b.dkPrivate);
  zeroizeBytes(b.privVaultSeed);
  zeroizeBytes(b.privVaultPrivateSeed);
}

const wipeBundle = wipeVaultBundle;

function cloneBundle(b: VaultKeyBundle): VaultKeyBundle {
  return {
    familyId: b.familyId,
    keyEpoch: b.keyEpoch,
    dkStandard: new Uint8Array(b.dkStandard),
    dkPrivate: b.dkPrivate ? new Uint8Array(b.dkPrivate) : null,
    privVaultSeed: b.privVaultSeed ? new Uint8Array(b.privVaultSeed) : null,
    privVaultPrivateSeed: b.privVaultPrivateSeed ? new Uint8Array(b.privVaultPrivateSeed) : null,
  };
}

// --- 2-of-2 Reload Custody (sessionStorage K_Reload + non-extractable IDB CryptoKey) ---
interface ReloadEnvelopeRecord {
  key: CryptoKey;
  outerIv: Uint8Array;
  innerIv: Uint8Array;
  ciphertext: Uint8Array;
}

// In-memory IDB stand-in when `indexedDB` is unavailable (e.g. Node/Vitest jsdom).
let memoryReloadRecord: ReloadEnvelopeRecord | null = null;

function openCustodyDb(): Promise<IDBDatabase | null> {
  if (typeof indexedDB === "undefined") return Promise.resolve(null);
  return new Promise((resolve) => {
    try {
      const req = indexedDB.open(IDB_NAME, 2);
      req.onupgradeneeded = () => {
        const db = req.result;
        if (!db.objectStoreNames.contains(IDB_STORE)) db.createObjectStore(IDB_STORE);
      };
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => resolve(null);
    } catch {
      resolve(null);
    }
  });
}

async function writeIdbRecord(record: ReloadEnvelopeRecord): Promise<void> {
  const db = await openCustodyDb();
  if (!db) {
    memoryReloadRecord = record;
    return;
  }
  await new Promise<void>((resolve) => {
    try {
      const tx = db.transaction(IDB_STORE, "readwrite");
      tx.objectStore(IDB_STORE).put(record, IDB_RECORD_ID);
      tx.oncomplete = () => {
        db.close();
        resolve();
      };
      tx.onerror = () => {
        db.close();
        resolve();
      };
    } catch {
      db.close();
      resolve();
    }
  });
}

async function readIdbRecord(): Promise<ReloadEnvelopeRecord | null> {
  const db = await openCustodyDb();
  if (!db) return memoryReloadRecord;
  return new Promise((resolve) => {
    try {
      const tx = db.transaction(IDB_STORE, "readonly");
      const getReq = tx.objectStore(IDB_STORE).get(IDB_RECORD_ID);
      getReq.onsuccess = () => {
        db.close();
        resolve((getReq.result as ReloadEnvelopeRecord | undefined) ?? null);
      };
      getReq.onerror = () => {
        db.close();
        resolve(null);
      };
    } catch {
      db.close();
      resolve(null);
    }
  });
}

async function deleteIdbRecord(): Promise<void> {
  memoryReloadRecord = null;
  const db = await openCustodyDb();
  if (!db) return;
  await new Promise<void>((resolve) => {
    try {
      const tx = db.transaction(IDB_STORE, "readwrite");
      tx.objectStore(IDB_STORE).delete(IDB_RECORD_ID);
      tx.oncomplete = () => {
        db.close();
        resolve();
      };
      tx.onerror = () => {
        db.close();
        resolve();
      };
    } catch {
      db.close();
      resolve();
    }
  });
}

interface SerializedReloadPayload {
  epoch: SignedGrantEpochWire | null;
  bundles: {
    familyId: string;
    keyEpoch: number;
    dkStandard: string;
    dkPrivate: string | null;
    privVaultSeed: string | null;
    privVaultPrivateSeed: string | null;
  }[];
  journalKeys?: {
    userId: string;
    vkJournal: string;
  }[];
}

function toArrayBuffer(u8: Uint8Array): ArrayBuffer {
  const copy = new Uint8Array(u8.byteLength);
  copy.set(u8);
  return copy.buffer;
}

/**
 * Write the reload share: what the share already holds, with `bundles` and `journalKeys` laid
 * over it. The page passes in only what it just stored, so the keys a worker holds are never
 * kept in the page to build this.
 */
async function persistReloadShare(
  bundles: VaultKeyBundle[],
  journalKeys: [string, Uint8Array][],
  epoch: SignedGrantEpochWire | null,
): Promise<void> {
  if (
    typeof sessionStorage === "undefined" ||
    (bundles.length === 0 && journalKeys.length === 0)
  ) {
    return;
  }
  let plainBytes: Uint8Array | null = null;
  try {
    const previous = await readReloadPayload();
    const merged = new Map((previous?.bundles ?? []).map((b) => [b.familyId.toLowerCase(), b]));
    for (const b of bundles) {
      merged.set(b.familyId.toLowerCase(), {
        familyId: b.familyId,
        keyEpoch: b.keyEpoch,
        dkStandard: b64uEncode(b.dkStandard),
        dkPrivate: b.dkPrivate ? b64uEncode(b.dkPrivate) : null,
        privVaultSeed: b.privVaultSeed ? b64uEncode(b.privVaultSeed) : null,
        privVaultPrivateSeed: b.privVaultPrivateSeed ? b64uEncode(b.privVaultPrivateSeed) : null,
      });
    }
    const journal = new Map((previous?.journalKeys ?? []).map((j) => [j.userId.toLowerCase(), j]));
    for (const [userId, vk] of journalKeys) {
      journal.set(userId.toLowerCase(), { userId: userId.toLowerCase(), vkJournal: b64uEncode(vk) });
    }
    const payload: SerializedReloadPayload = {
      epoch: epoch ?? previous?.epoch ?? null,
      bundles: Array.from(merged.values()),
      journalKeys: Array.from(journal.values()),
    };

    const kReloadBytes = crypto.getRandomValues(new Uint8Array(32));
    const kReloadKey = await crypto.subtle.importKey(
      "raw",
      toArrayBuffer(kReloadBytes),
      { name: "AES-GCM" },
      false,
      ["encrypt"],
    );
    const kIdb = await crypto.subtle.generateKey(
      { name: "AES-GCM", length: 256 },
      false, // non-extractable Hardware/Browser key!
      ["encrypt", "decrypt"],
    );

    const innerIv = crypto.getRandomValues(new Uint8Array(12));
    const outerIv = crypto.getRandomValues(new Uint8Array(12));
    const aad = utf8Bytes("dm-tno-reload-2of2-v1");
    plainBytes = utf8Bytes(JSON.stringify(payload));
    const innerCt = await crypto.subtle.encrypt(
      { name: "AES-GCM", iv: toArrayBuffer(innerIv), additionalData: toArrayBuffer(aad) },
      kReloadKey,
      toArrayBuffer(plainBytes),
    );
    const outerCt = new Uint8Array(
      await crypto.subtle.encrypt(
        { name: "AES-GCM", iv: toArrayBuffer(outerIv), additionalData: toArrayBuffer(aad) },
        kIdb,
        innerCt,
      ),
    );
    sessionStorage.setItem(VAULT_RELOAD_SESSION_KEY, b64uEncode(kReloadBytes));
    kReloadBytes.fill(0);
    await writeIdbRecord({ key: kIdb, outerIv, innerIv, ciphertext: outerCt });
  } catch {
    /* private browsing / blocked storage degrades cleanly to RAM-only custody */
  } finally {
    plainBytes?.fill(0);
  }
}

/** The reload share's contents, or null when there is none or it does not open. */
async function readReloadPayload(): Promise<SerializedReloadPayload | null> {
  if (typeof sessionStorage === "undefined") return null;
  try {
    const shareA = sessionStorage.getItem(VAULT_RELOAD_SESSION_KEY);
    if (!shareA) return null;
    const record = await readIdbRecord();
    if (!record) return null;

    const kReloadBytes = b64uDecode(shareA);
    if (kReloadBytes.length !== 32) return null;
    const kReloadKey = await crypto.subtle.importKey(
      "raw",
      toArrayBuffer(kReloadBytes),
      { name: "AES-GCM" },
      false,
      ["decrypt"],
    );
    kReloadBytes.fill(0);

    const aad = utf8Bytes("dm-tno-reload-2of2-v1");
    const innerCt = await crypto.subtle.decrypt(
      {
        name: "AES-GCM",
        iv: toArrayBuffer(record.outerIv),
        additionalData: toArrayBuffer(aad),
      },
      record.key,
      toArrayBuffer(record.ciphertext),
    );
    const plainBuf = new Uint8Array(
      await crypto.subtle.decrypt(
        {
          name: "AES-GCM",
          iv: toArrayBuffer(record.innerIv),
          additionalData: toArrayBuffer(aad),
        },
        kReloadKey,
        innerCt,
      ),
    );
    const decoded = JSON.parse(new TextDecoder().decode(plainBuf)) as SerializedReloadPayload;
    plainBuf.fill(0);
    return decoded;
  } catch {
    return null;
  }
}

export async function restoreVaultCustodyFromReloadShare(): Promise<boolean> {
  if (fallbackBundles.size > 0 || fallbackJournalKeys.size > 0) return true;
  try {
    const decoded = await readReloadPayload();
    if (!decoded) return false;
    restoreUnreadableFamilies();

    const bundles: VaultKeyBundle[] = decoded.bundles.map((b) => ({
      familyId: b.familyId,
      keyEpoch: b.keyEpoch,
      dkStandard: b64uDecode(b.dkStandard),
      dkPrivate: b.dkPrivate ? b64uDecode(b.dkPrivate) : null,
      privVaultSeed: b.privVaultSeed ? b64uDecode(b.privVaultSeed) : null,
      privVaultPrivateSeed: b.privVaultPrivateSeed ? b64uDecode(b.privVaultPrivateSeed) : null,
    }));
    try {
      for (const jk of decoded.journalKeys ?? []) {
        const raw = b64uDecode(jk.vkJournal);
        try {
          await storeJournalKey(jk.userId, raw, { persistReload: false });
        } finally {
          raw.fill(0);
        }
      }
      if (bundles.length > 0) {
        await storeVaultBundles(bundles, decoded.epoch ?? undefined, { persistReload: false });
      } else if (decoded.epoch) {
        try {
          await cacheVaultEpoch(decoded.epoch);
        } catch (err) {
          if (!(err instanceof Error && err.message === "grant epoch outside validity window")) {
            throw err;
          }
        }
      }
      return true;
    } finally {
      for (const b of bundles) wipeBundle(b);
    }
  } catch {
    return false;
  }
}

// --- Public Custody Operations -----------------------------------------------
export function parseSignedEpoch(raw: unknown): SignedGrantEpochWire | null {
  if (!raw || typeof raw !== "object") return null;
  const o = raw as Record<string, unknown>;
  if (
    typeof o.kid === "string" &&
    typeof o.issued_at === "number" &&
    typeof o.expires_at === "number" &&
    typeof o.public_key === "string" &&
    typeof o.issuer_public_key === "string" &&
    typeof o.signature === "string"
  ) {
    return {
      kid: o.kid,
      issued_at: o.issued_at,
      expires_at: o.expires_at,
      public_key: o.public_key,
      issuer_public_key: o.issuer_public_key,
      signature: o.signature,
    };
  }
  return null;
}

const openings = new Set<Promise<void>>();

/**
 * Hold the app back while a sign-in stores its session and then opens the keys. The session is
 * active before the keys are in place, and a record read in that gap is answered `vault_locked`,
 * which would ask for the password that was typed a moment ago. Returns the release, to call
 * whether or not the keys opened, so a vault that really stays locked still asks. Never held
 * across a step that waits for the person: any session this tab adopts meanwhile waits too. A
 * sign-up needs no hold: nobody is published until its recovery phrase is acknowledged
 * (`recovery_pending`).
 */
export function holdForVaultOpening(): () => void {
  let settle!: () => void;
  const opening = new Promise<void>((resolve) => { settle = resolve; });
  openings.add(opening);
  return () => {
    openings.delete(opening);
    settle();
  };
}

/** Resolves once no sign-in is still opening its keys. Never rejects. */
export async function vaultOpeningSettled(): Promise<void> {
  while (openings.size) await Promise.all(openings);
}

/**
 * Record that the OPAQUE flow opened this login's session: such a session never takes unwrapped
 * demo keys (`unlockFromVaultKeys`). Kept in `localStorage` so a reload or a second tab knows too;
 * removed at every session boundary.
 */
export function markOpaqueSession(userId: string): void {
  if (!userId) return;
  opaqueSessionUserId = userId.toLowerCase();
  try {
    if (typeof localStorage !== "undefined") {
      localStorage.setItem(OPAQUE_SESSION_KEY, opaqueSessionUserId);
    }
  } catch {
    /* blocked storage: the in-memory mark still holds for this page */
  }
}

export function isOpaqueSession(userId: string | null | undefined): boolean {
  if (!userId) return false;
  const k = userId.toLowerCase();
  if (opaqueSessionUserId === k) return true;
  try {
    return typeof localStorage !== "undefined" && localStorage.getItem(OPAQUE_SESSION_KEY) === k;
  } catch {
    return false;
  }
}

function clearOpaqueSession(): void {
  opaqueSessionUserId = null;
  clearDemoSession();
  try {
    if (typeof localStorage !== "undefined") localStorage.removeItem(OPAQUE_SESSION_KEY);
  } catch {
    /* ignore */
  }
}

let demoSession = false;

/** A real account is signed in here, so a demo mark left in this tab (a restored tab can keep one)
 *  must not leave its journal unsealed. */
export function clearDemoSession(): void {
  demoSession = false;
  try {
    if (typeof sessionStorage !== "undefined") sessionStorage.removeItem(DEMO_SESSION_KEY);
  } catch {
    /* ignore */
  }
}

/**
 * Record that this tab signed in to the public demo. Only then are the unwrapped
 * `demo_bundles` of `GET /auth/vault-keys` taken (`unlockFromVaultKeys`): anywhere else a
 * server that sends them is substituting keys it knows. Kept in `sessionStorage` so a reload
 * of the demo keeps working; removed at every session boundary.
 */
export function markDemoSession(): void {
  demoSession = true;
  try {
    if (typeof sessionStorage !== "undefined") sessionStorage.setItem(DEMO_SESSION_KEY, "1");
  } catch {
    /* blocked storage: the in-memory mark still holds for this page */
  }
}

export function isDemoSession(): boolean {
  if (demoSession) return true;
  try {
    return typeof sessionStorage !== "undefined" && sessionStorage.getItem(DEMO_SESSION_KEY) === "1";
  } catch {
    return false;
  }
}

/**
 * Whether `userId`'s own journal prose must leave this browser sealed: always, except in the public
 * demo, whose journal is not sealed. A caller that gets `true` seals or refuses
 * (`requireClientJournalCiphertext`); it never sends the prose as plain `text`.
 */
export function mustSealOwnJournal(userId: string | null | undefined): boolean {
  return Boolean(userId) && (isOpaqueSession(userId) || !isDemoSession());
}

/** The server-date correction (seconds) the epoch checks add to this device's clock. */
export function vaultClockSkewSec(): number {
  return fallbackClockSkewSec;
}

export function updateVaultClockSkew(serverDateHeader?: string | null): number {
  if (!serverDateHeader) return fallbackClockSkewSec;
  const parsedMs = Date.parse(serverDateHeader);
  if (!Number.isFinite(parsedMs)) return fallbackClockSkewSec;
  const skew = Math.round(parsedMs / 1000) - Math.floor(Date.now() / 1000);
  fallbackClockSkewSec = Math.abs(skew) <= 900 ? skew : 0;
  return fallbackClockSkewSec;
}

export async function cacheVaultEpoch(
  epoch: SignedGrantEpochWire,
  serverDateHeader?: string | null,
): Promise<void> {
  const skew = updateVaultClockSkew(serverDateHeader);
  const nowSec = Math.floor(Date.now() / 1000) + skew;
  await ensureServerKeysPinned({ epoch, nowSec });
  if (fallbackEpoch && epoch.issued_at + 3600 < fallbackEpoch.issued_at) {
    throw new Error("grant epoch rollback rejected");
  }
  fallbackEpoch = epoch;
  await callWorker({
    type: "SET_EPOCH",
    epoch,
    clockSkewSec: skew,
    pinnedIssuer: epoch.issuer_public_key,
  });
}

export async function cacheVaultEpochFromHeader(
  headerVal: string | null | undefined,
  serverDateHeader?: string | null,
): Promise<void> {
  if (!headerVal) return;
  try {
    const parsed = parseSignedEpoch(JSON.parse(headerVal));
    if (parsed) await cacheVaultEpoch(parsed, serverDateHeader);
  } catch {
    /* ignore malformed header */
  }
}

export async function storeVaultBundles(
  bundles: VaultKeyBundle[],
  epoch?: SignedGrantEpochWire | null,
  opts: { persistReload?: boolean } = {},
): Promise<void> {
  let effectiveEpoch: SignedGrantEpochWire | null = epoch ?? null;
  if (effectiveEpoch) {
    const nowSec = Math.floor(Date.now() / 1000) + fallbackClockSkewSec;
    try {
      await ensureServerKeysPinned({ epoch: effectiveEpoch, nowSec });
    } catch (err) {
      if (err instanceof Error && err.message === "grant epoch outside validity window") {
        effectiveEpoch = null;
        if (fallbackEpoch && fallbackEpoch.expires_at + 300 < nowSec) {
          fallbackEpoch = null;
        }
      } else {
        throw err;
      }
    }
    if (effectiveEpoch) {
      if (fallbackEpoch && effectiveEpoch.issued_at + 3600 < fallbackEpoch.issued_at) {
        throw new Error("grant epoch rollback rejected");
      }
      fallbackEpoch = effectiveEpoch;
    }
  }
  const inWorker = await callWorker<number>({
    type: "STORE_BUNDLES",
    bundles,
    epoch: effectiveEpoch,
    clockSkewSec: fallbackClockSkewSec,
    pinnedIssuer: effectiveEpoch?.issuer_public_key,
  });
  // The page keeps its own copy only when there is no worker to hold the keys.
  for (const b of bundles) {
    const k = b.familyId.toLowerCase();
    const prev = fallbackBundles.get(k);
    if (prev) wipeBundle(prev);
    if (inWorker === null) fallbackBundles.set(k, cloneBundle(b));
    else fallbackBundles.delete(k);
    if (b.dkPrivate) privateKeyArrived(k);
    forgetUnreadable(k, (unopened) => unopened > b.keyEpoch);
  }
  if (opts.persistReload !== false) {
    await persistReloadShare(bundles, [], fallbackEpoch);
  }
}

/** The key epoch of the bundle this browser holds for a family, or null when it holds none. */
export async function heldKeyEpoch(familyId: string): Promise<number | null> {
  const k = familyId.toLowerCase();
  const own = fallbackBundles.get(k);
  if (own) return own.keyEpoch;
  const listed = await callWorker<{ familyId: string; keyEpoch: number }[]>({ type: "LIST_BUNDLES" });
  return listed?.find((b) => b.familyId.toLowerCase() === k)?.keyEpoch ?? null;
}

export async function hasVaultBundle(familyId: string): Promise<boolean> {
  const k = familyId.toLowerCase();
  if (fallbackBundles.has(k)) return true;
  const workerHas = await callWorker<boolean>({ type: "HAS_BUNDLE", familyId: k });
  return Boolean(workerHas);
}

export async function getUnlockedTier1ForEscrow(
  familyId: string,
): Promise<{ dkStandard: Uint8Array; privVaultSeed: Uint8Array } | null> {
  const k = familyId.toLowerCase();
  const b = fallbackBundles.get(k);
  if (b && b.privVaultSeed) {
    return {
      dkStandard: new Uint8Array(b.dkStandard),
      privVaultSeed: new Uint8Array(b.privVaultSeed),
    };
  }
  const fromWorker = await callWorker<{ dkStandard: Uint8Array; privVaultSeed: Uint8Array } | null>({
    type: "GET_TIER1_ESCROW",
    familyId: k,
  });
  if (!fromWorker || !fromWorker.dkStandard || !fromWorker.privVaultSeed) return null;
  return {
    dkStandard: new Uint8Array(fromWorker.dkStandard),
    privVaultSeed: new Uint8Array(fromWorker.privVaultSeed),
  };
}

/**
 * After an email change the server marks the owner's 72-hour recovery copies out of date
 * (`recovery_escrow_stale`): the recovery service checks a hold against the address a copy was
 * sealed with. Seal each one again under the current address from the keys this browser holds,
 * and send it (`POST /auth/strict-tno` with only `recovery_hsm_wrapped`). A family this browser
 * has not unlocked, or a recovery key that is not pinned, is skipped: the Security page says the
 * copy needs updating. Never throws; returns how many copies were sealed again.
 * Twins: Android `VaultCustody.resealStaleRecoveryCopies`, iOS `VaultCustody.resealStaleRecoveryCopies`.
 */
export async function resealStaleRecoveryCopies(params: {
  vaultKeys: Schemas["VaultKeysOut"];
  email: () => Promise<string>;
  pubRecovery: () => Promise<string | null | undefined>;
  send: (body: { family_id: string; recovery_hsm_wrapped: string }) => Promise<unknown>;
}): Promise<number> {
  const stale = (params.vaultKeys.family_keys ?? []).filter((fk) => fk.recovery_escrow_stale);
  if (stale.length === 0) return 0;
  let resealed = 0;
  try {
    const pubRecoveryB64 = await params.pubRecovery();
    if (!pubRecoveryB64) return 0;
    const pubRecovery = b64uDecode(pubRecoveryB64);
    await verifyPinnedRecoveryKey(pubRecovery);
    const email = await params.email();
    for (const fk of stale) {
      // An older key would make a recovery copy that opens nothing.
      if ((await heldKeyEpoch(fk.family_id)) !== fk.key_epoch) continue;
      const tier1 = await getUnlockedTier1ForEscrow(fk.family_id);
      if (!tier1) continue;
      let sealed: Uint8Array;
      try {
        sealed = await sealTier1ToRecovery({
          pubRecovery,
          familyId: fk.family_id,
          ownerUserId: params.vaultKeys.user_id,
          email,
          dkStandard: tier1.dkStandard,
          privVaultSeed: tier1.privVaultSeed,
        });
      } finally {
        tier1.dkStandard.fill(0);
        tier1.privVaultSeed.fill(0);
      }
      try {
        await params.send({ family_id: fk.family_id, recovery_hsm_wrapped: b64uEncode(sealed) });
        resealed += 1;
      } finally {
        sealed.fill(0);
      }
    }
  } catch {
    /* left out of date: the next unlock tries again, and the Security page says so */
  }
  return resealed;
}

export function canSealVaultGrantSync(
  path: string,
  familyIdOverride?: string | null,
): boolean {
  const fid = (familyIdOverride?.trim() || familyIdFromApiPath(path))?.toLowerCase() ?? null;
  if (!fid) return false;
  if (fallbackBundles.has(fid) && fallbackEpoch !== null) return true;
  return getWorkerPort() !== null;
}

export interface VaultGrantScopeOptions {
  includePrivate?: boolean;
  includeBlindSeeds?: boolean;
}

export interface JournalAadOptions {
  familyId?: string | null;
  entryId?: string | null;
}

export async function vaultGrantHeaderForRequest(
  path: string,
  method: string,
  bearerToken: string,
  familyIdOverride?: string | null,
  opts?: VaultGrantScopeOptions,
): Promise<string | null> {
  const fid = (familyIdOverride?.trim() || familyIdFromApiPath(path))?.toLowerCase() ?? null;
  if (!fid || !bearerToken) return null;
  const includePrivate = Boolean(opts?.includePrivate);
  const includeBlindSeeds = Boolean(opts?.includeBlindSeeds);
  try {
    const fromWorker = await callWorker<string | null>({
      type: "SEAL_GRANT",
      familyId: fid,
      bearerToken,
      method,
      path,
      clockSkewSec: fallbackClockSkewSec,
      includePrivate,
      includeBlindSeeds,
    });
    if (fromWorker) return fromWorker;
  } catch {
    return null;
  }

  const bundle = fallbackBundles.get(fid);
  if (!bundle || !fallbackEpoch) return null;
  // Seal only to an epoch whose issuer is one of the pinned keys (primary, backup or the confirmed
  // first-use pin). No readable pin at all means blocked storage; the cached epoch itself only
  // exists because `ensureServerKeysPinned` passed for it.
  const pinned = pinnedIssuerKeys();
  let pinnedIssuer: Uint8Array | undefined;
  if (pinned.length > 0) {
    let epochIssuer: Uint8Array;
    try {
      epochIssuer = b64uDecode(fallbackEpoch.issuer_public_key);
    } catch {
      return null;
    }
    pinnedIssuer = pinned.find((key) => constantTimeEqual(key, epochIssuer));
    if (!pinnedIssuer) return null;
  }
  // Minimal grant: the private key and the ingest seeds ride only when the caller asks, and the
  // caller (`request` in api.ts) asks only after the server's own 428 for this request. The
  // private ingest seed never rides without the private key.
  const scopedBundle: VaultKeyBundle = {
    familyId: bundle.familyId,
    keyEpoch: bundle.keyEpoch,
    dkStandard: bundle.dkStandard,
    dkPrivate: includePrivate ? (bundle.dkPrivate ?? null) : null,
    privVaultSeed: includeBlindSeeds ? (bundle.privVaultSeed ?? null) : null,
    privVaultPrivateSeed:
      includeBlindSeeds && includePrivate ? (bundle.privVaultPrivateSeed ?? null) : null,
    noPrivateKey: !bundle.dkPrivate,
  };
  const timestamp = Math.max(0, Math.floor(Date.now() / 1000) + fallbackClockSkewSec);
  try {
    return await sealVaultGrant({
      epoch: fallbackEpoch,
      bundle: scopedBundle,
      bearerToken,
      method,
      path,
      timestamp,
      pinnedIssuerPublicKey: pinnedIssuer,
    });
  } catch {
    return null;
  }
}

export async function prepareVaultRequestHeaders(params: {
  path: string;
  method: string;
  bearerToken: string;
  familyIdOverride?: string | null;
  includePrivate?: boolean;
  includeBlindSeeds?: boolean;
}): Promise<Record<string, string>> {
  const grant = await vaultGrantHeaderForRequest(
    params.path,
    params.method,
    params.bearerToken,
    params.familyIdOverride,
    {
      includePrivate: params.includePrivate,
      includeBlindSeeds: params.includeBlindSeeds,
    },
  );
  return grant ? { "X-Vault-Grant": grant } : {};
}

export async function storeJournalKey(
  userId: string,
  vkJournal: Uint8Array,
  opts: { persistReload?: boolean } = {},
): Promise<void> {
  if (vkJournal.length !== 32 || !userId) return;
  const k = userId.toLowerCase();
  const inWorker = await callWorker<boolean>({ type: "STORE_JOURNAL_KEY", userId: k, vkJournal: new Uint8Array(vkJournal) });
  const prev = fallbackJournalKeys.get(k);
  if (prev) zeroizeBytes(prev);
  if (inWorker === null) fallbackJournalKeys.set(k, new Uint8Array(vkJournal));
  else fallbackJournalKeys.delete(k);
  if (opts.persistReload !== false) {
    await persistReloadShare([], [[k, vkJournal]], fallbackEpoch);
  }
}

export async function hasJournalKey(userId: string): Promise<boolean> {
  const k = userId.toLowerCase();
  if (fallbackJournalKeys.has(k)) return true;
  const workerHas = await callWorker<boolean>({ type: "HAS_JOURNAL_KEY", userId: k });
  return Boolean(workerHas);
}

/** Whose journal an entry belongs to: the family and the person on screen. */
export type JournalPlace = { familyId: string; memberId: string };

export async function encryptClientJournalText(
  authorUserId: string,
  entryDateIso: string,
  plaintext: string,
  place: JournalPlace,
): Promise<string | null> {
  if (!authorUserId || !plaintext) return null;
  const { familyId, memberId } = place;
  const fromWorker = await callWorker<string | null>({
    type: "SEAL_JOURNAL",
    authorUserId,
    entryDateIso,
    plaintext,
    familyId,
    memberId,
  });
  if (fromWorker) return fromWorker;
  const vk = fallbackJournalKeys.get(authorUserId.toLowerCase());
  if (!vk) return null;
  return encryptJournalProse({
    vkJournal: vk,
    text: plaintext,
    authorUserId,
    entryDateIso,
    familyId,
    memberId,
  });
}

export async function requireClientJournalCiphertext(
  authorUserId: string,
  entryDateIso: string,
  plaintext: string,
  place: JournalPlace,
): Promise<string> {
  const sealed = await encryptClientJournalText(authorUserId, entryDateIso, plaintext, place);
  if (!sealed) {
    throw journalKeyLockedError();
  }
  return sealed;
}

/** The refusal for own-journal prose that cannot be sealed or read here: nothing was sent, and
 *  the unlock prompt is raised. */
export function journalKeyLockedError(): Error {
  if (typeof window !== "undefined") {
    window.dispatchEvent(new CustomEvent(VAULT_LOCKED_EVENT, { detail: { code: "vault_locked" } }));
  }
  return Object.assign(new Error(JOURNAL_KEY_LOCKED_MESSAGE), { status: 428, nothingSent: true });
}

/** The words and the place inside the seal, or null when this browser can't open them. */
export async function openClientJournalText(
  authorUserId: string,
  entryDateIso: string,
  encryptedTextB64: string,
  opts?: JournalAadOptions,
): Promise<OpenedJournal | null> {
  if (!authorUserId || !encryptedTextB64) return null;
  const sealed = { authorUserId, entryDateIso, encryptedTextB64, familyId: opts?.familyId, entryId: opts?.entryId };
  const fromWorker = await callWorker<OpenedJournal | null>({ type: "OPEN_JOURNAL", ...sealed });
  if (fromWorker) return fromWorker;
  const vk = fallbackJournalKeys.get(authorUserId.toLowerCase());
  if (!vk) return null;
  return decryptJournalProse({ vkJournal: vk, ...sealed }).catch(() => null);
}

export async function decryptClientJournalText(
  ...sealed: Parameters<typeof openClientJournalText>
): Promise<string | null> {
  return (await openClientJournalText(...sealed))?.text ?? null;
}

/** Whether the words were sealed for this journal. False for one that an import or a move brought,
 *  for one that an older version of the app sealed, and for one a server put in the wrong list. */
export const journalWrittenHere = (opened: OpenedJournal, place: JournalPlace): boolean =>
  opened.familyId === place.familyId.trim().toLowerCase() && opened.memberId === place.memberId.trim().toLowerCase();

// --- Device-sealed outward sharing (ADR-0061) -----------------------------------
// The family keys never leave the worker (or the in-page fallback): callers hand in the secret
// and get back the sealed value, and the reverse.

/** Seal a secret under this family's DK_Standard (slot 1) or DK_Private (slot 2); null when that
 *  key is not unlocked on this device. */
export async function wrapUnderUnlockedFamilyKey(
  familyId: string,
  slot: 1 | 2,
  secret: Uint8Array,
  aad: Uint8Array,
): Promise<Uint8Array | null> {
  const k = familyId.toLowerCase();
  const fromWorker = await callWorker<Uint8Array | null>({ type: "OUTWARD_WRAP", familyId: k, slot, secret, aad });
  if (fromWorker) return new Uint8Array(fromWorker);
  const b = fallbackBundles.get(k);
  const dk = slot === 2 ? b?.dkPrivate : b?.dkStandard;
  if (!dk) return null;
  return wrapUnderFamilyKey({ dk, slot, secret, aad });
}

/** Open a value with this family's key named by its slot byte; null when locked or refused. */
export async function unwrapUnderUnlockedFamilyKey(
  familyId: string,
  value: Uint8Array,
  aad: Uint8Array,
): Promise<Uint8Array | null> {
  const k = familyId.toLowerCase();
  const fromWorker = await callWorker<Uint8Array | null>({ type: "OUTWARD_UNWRAP", familyId: k, value, aad });
  if (fromWorker) return new Uint8Array(fromWorker);
  const b = fallbackBundles.get(k);
  const dk = value[0] === 2 ? b?.dkPrivate : b?.dkStandard;
  if (!dk) return null;
  try {
    return (await unwrapUnderFamilyKey({ dk, value, aad })).secret;
  } catch {
    return null;
  }
}

/** Whether this device holds the family's private key (the pending-work `private_keys` flag). */
export async function holdsPrivateFamilyKey(familyId: string): Promise<boolean> {
  const probe = new Uint8Array(32);
  const sealed = await wrapUnderUnlockedFamilyKey(familyId, 2, probe, new Uint8Array(0));
  return sealed !== null;
}

/** Open an X-Wing wrap addressed to this family's standard vault key (an emergency release's
 *  shares); null when the vault is locked or the wrap does not open. */
export async function unwrapToFamilyVault(
  familyId: string,
  wrapped: Uint8Array,
  aad: Uint8Array,
): Promise<Uint8Array | null> {
  const k = familyId.toLowerCase();
  const fromWorker = await callWorker<Uint8Array | null>({ type: "VAULT_UNWRAP_XWING", familyId: k, wrapped, aad });
  if (fromWorker) return new Uint8Array(fromWorker);
  const b = fallbackBundles.get(k);
  if (!b?.privVaultSeed) return null;
  try {
    return await unwrapWithVaultSeed(b.privVaultSeed, wrapped, aad);
  } catch {
    return null;
  }
}

/** This family's own vault public key, derived from the vault seed held on this device (never a
 *  key the server names); null when the vault is not unlocked here. */
export async function ownVaultPublicKey(familyId: string): Promise<Uint8Array | null> {
  const k = familyId.toLowerCase();
  const fromWorker = await callWorker<Uint8Array | null>({ type: "VAULT_PUBLIC_KEY", familyId: k });
  if (fromWorker) return new Uint8Array(fromWorker);
  const b = fallbackBundles.get(k);
  return b?.privVaultSeed ? vaultPublicKeyFromSeed(b.privVaultSeed) : null;
}

export async function clearVaultCustody(): Promise<void> {
  clearPendingTwofaMuk();
  clearOpaqueSession();
  publishFamilyKeyStates(new Map(), new Map());
  for (const b of fallbackBundles.values()) wipeBundle(b);
  fallbackBundles.clear();
  for (const k of fallbackJournalKeys.values()) zeroizeBytes(k);
  fallbackJournalKeys.clear();
  fallbackEpoch = null;
  fallbackClockSkewSec = 0;
  try {
    if (typeof sessionStorage !== "undefined") {
      sessionStorage.removeItem(VAULT_RELOAD_SESSION_KEY);
      sessionStorage.removeItem(UNREADABLE_FAMILIES_SESSION_KEY);
    }
  } catch {
    /* ignore */
  }
  await Promise.all([
    deleteIdbRecord(),
    Promise.resolve(callWorker({ type: "CLEAR" })).catch(() => {}),
  ]);
}

// Subscribe to browser session boundaries so sign-out or session replacement wipes custody.
// Server key pins intentionally survive logout.
if (typeof window !== "undefined") {
  const wipeSyncAndAsync = () => {
    clearPendingTwofaMuk();
    for (const b of fallbackBundles.values()) wipeBundle(b);
    fallbackBundles.clear();
    for (const k of fallbackJournalKeys.values()) zeroizeBytes(k);
    fallbackJournalKeys.clear();
    fallbackEpoch = null;
    try {
      sessionStorage.removeItem(VAULT_RELOAD_SESSION_KEY);
      sessionStorage.removeItem(UNREADABLE_FAMILIES_SESSION_KEY);
    } catch {
      /* ignore */
    }
    void clearVaultCustody();
  };
  window.addEventListener("dm-local-phi-cleared", wipeSyncAndAsync);
  window.addEventListener("dm-session-ended", wipeSyncAndAsync);
  window.addEventListener("dm-browser-boundary", wipeSyncAndAsync);
}

// --- High-level OPAQUE v3 Registration, Login, Unlock & Escrow Helpers -------
const RECOVERY_WORDS = [
  "anchor", "autumn", "beacon", "birch", "breeze", "canyon", "cedar", "cipher",
  "cobalt", "coral", "crystal", "dawn", "delta", "ember", "falcon", "fjord",
  "forest", "glacier", "granite", "harbor", "horizon", "ivory", "jasper", "lantern",
  "linen", "maple", "meadow", "meridian", "mist", "nebula", "obsidian", "onyx",
  "opal", "orbit", "osprey", "pebble", "phoenix", "pine", "quartz", "raven",
  "ridge", "river", "saffron", "sage", "sequoia", "shadow", "silver", "solstice",
  "sparrow", "spruce", "summit", "timber", "topaz", "tundra", "velvet", "vermilion",
  "vertex", "violet", "voyage", "willow", "winter", "zephyr", "zenith", "zircon",
];

/** Generate a 24-word client Recovery Key (144 bits of entropy; not a BIP39 mnemonic). */
export function generateRecoveryPhrase24(): string {
  const rnd = crypto.getRandomValues(new Uint8Array(24));
  return Array.from(rnd, (b) => RECOVERY_WORDS[b & 63]).join(" ");
}

export async function prepareOpaqueRegistration(
  password: string,
  secretKey?: string | null,
): Promise<{ blindScalar: bigint; blindedElementB64: string }> {
  const { blindScalar, blindedElement } = await oprfBlind(password, { secretKey });
  return { blindScalar, blindedElementB64: b64uEncode(blindedElement) };
}

export async function buildOpaqueRegistrationFinish(params: {
  password: string;
  secretKey?: string | null;
  email: string;
  blindScalar: bigint;
  startOut: Schemas["OpaqueRegisterStartOut"];
  strictTno?: boolean;
  ksf?: OpaqueKsf;
}): Promise<{
  finishIn: Schemas["OpaqueRegisterFinishIn"];
  bundle: VaultKeyBundle;
  vkJournal: Uint8Array;
  recoveryPhrase: string;
}> {
  const { registrationRecord, muk } = await opaqueClientFinishRegistration({
    password: params.password,
    blindScalar: params.blindScalar,
    evaluatedElement: b64uDecode(params.startOut.evaluated_element),
    serverPublicKey: b64uDecode(params.startOut.server_public_key),
    userIdentity: params.email.trim().toLowerCase(),
    secretKey: params.secretKey,
    ksf: params.ksf,
  });

  const userXwingSeed = crypto.getRandomValues(new Uint8Array(32));
  const userEdSeed = crypto.getRandomValues(new Uint8Array(32));
  try {
    const vkJournal = crypto.getRandomValues(new Uint8Array(32));
    const userXwingKp = xwingKeygenDerand(userXwingSeed);
    const userEdPub = await ed25519PublicKeyFromSeed(userEdSeed);
    const wrappedUser = await wrapUserPrivateBundle({
      muk,
      xwingSeed: userXwingSeed,
      ed25519Seed: userEdSeed,
      userId: params.startOut.user_id,
    });
    const wrappedVkJournal = await wrapVkJournal({
      muk,
      vkJournal,
      userId: params.startOut.user_id,
    });

    const dkStandard = crypto.getRandomValues(new Uint8Array(32));
    const dkPrivate = crypto.getRandomValues(new Uint8Array(32));
    const pvSeed = crypto.getRandomValues(new Uint8Array(32));
    const pvpSeed = crypto.getRandomValues(new Uint8Array(32));
    const pvKp = xwingKeygenDerand(pvSeed);
    const pvpKp = xwingKeygenDerand(pvpSeed);

    const familyId = params.startOut.family_id;
    const userId = params.startOut.user_id;
    const vkAad = utf8Bytes(`fmk:v3:${familyId}:${userId}:1`);
    const vkBundle = concatBytes(dkStandard, pvSeed, dkPrivate, pvpSeed);
    let wrappedVk: Uint8Array;
    try {
      wrappedVk = await wrapKeyToXwing(userXwingKp.publicKey, vkBundle, vkAad);
    } finally {
      vkBundle.fill(0);
    }

    const [wrappedVkSig, pvSig, pvpSig, kcStd, kcPriv] = await Promise.all([
      ed25519Sign(userEdSeed, concatBytes(utf8Bytes("dm-fmk-sig-v3|"), vkAad, utf8Bytes("|"), wrappedVk)),
      ed25519Sign(userEdSeed, concatBytes(utf8Bytes(`dm-pv-sig-v3|${familyId}|1|1|`), pvKp.publicKey)),
      ed25519Sign(userEdSeed, concatBytes(utf8Bytes(`dm-pv-sig-v3|${familyId}|1|2|`), pvpKp.publicKey)),
      // The family's key commitments: sent once, here, by the device that made the
      // keys; the server refuses any other key at this epoch from then on.
      commitStandard(dkStandard, familyId, 1),
      commitPrivate(dkPrivate, familyId, 1),
    ]);

    const strictTno = Boolean(params.strictTno);
    let recoveryHsmWrapped: string | null = null;
    if (!strictTno && params.startOut.pub_recovery) {
      const pubRecoveryBytes = b64uDecode(params.startOut.pub_recovery);
      await verifyPinnedRecoveryKey(pubRecoveryBytes);
      const sealed = await sealTier1ToRecovery({
        pubRecovery: pubRecoveryBytes,
        familyId,
        ownerUserId: userId,
        email: params.email,
        dkStandard,
        privVaultSeed: pvSeed,
      });
      recoveryHsmWrapped = b64uEncode(sealed);
    }

    const recoveryPhrase = generateRecoveryPhrase24();
    // Seal full 128B vault bundle under the 24-word Recovery Key via Argon2id 0x04 (173 B):
    const recPlain = concatBytes(dkStandard, pvSeed, dkPrivate, pvpSeed);
    let recoveryWrappedBytes: Uint8Array;
    try {
      recoveryWrappedBytes = await wrapVaultToRecoveryKey({
        recoveryKey: recoveryPhrase,
        familyId,
        bundle128: recPlain,
      });
    } finally {
      recPlain.fill(0);
    }
    const recoveryWrapped = b64uEncode(recoveryWrappedBytes);

    return {
      finishIn: {
        ceremony_id: params.startOut.ceremony_id,
        opaque_record: b64uEncode(registrationRecord),
        has_secret_key: Boolean(params.secretKey && params.secretKey.trim()),
        pub_user_kem: b64uEncode(userXwingKp.publicKey),
        pub_user_sign: b64uEncode(userEdPub),
        wrapped_user_keys: b64uEncode(wrappedUser),
        wrapped_vk_journal: b64uEncode(wrappedVkJournal),
        pub_vault: b64uEncode(pvKp.publicKey),
        pub_vault_owner_sig: b64uEncode(pvSig),
        pub_vault_private: b64uEncode(pvpKp.publicKey),
        pub_vault_private_owner_sig: b64uEncode(pvpSig),
        wrapped_vk: b64uEncode(wrappedVk),
        wrapped_vk_sig: b64uEncode(wrappedVkSig),
        recovery_wrapped: recoveryWrapped,
        strict_tno: strictTno,
        recovery_hsm_wrapped: recoveryHsmWrapped,
        kc_std: b64uEncode(kcStd),
        kc_priv: b64uEncode(kcPriv),
      },
      bundle: {
        familyId,
        keyEpoch: 1,
        dkStandard,
        dkPrivate,
        privVaultSeed: pvSeed,
        privVaultPrivateSeed: pvpSeed,
      },
      vkJournal,
      recoveryPhrase,
    };
  } finally {
    userXwingSeed.fill(0);
    userEdSeed.fill(0);
    muk.fill(0);
  }
}

export async function startOpaqueLoginClient(params: {
  email: string;
  password: string;
  secretKey?: string | null;
  ksf?: OpaqueKsf;
}): Promise<{ state: OpaqueClientLoginState; ke1B64: string }> {
  const state = await opaqueClientStartLogin({
    password: params.password,
    userIdentity: params.email.trim().toLowerCase(),
    secretKey: params.secretKey,
    ksf: params.ksf,
  });
  return { state, ke1B64: b64uEncode(state.ke1) };
}

export async function finishOpaqueLoginClient(
  state: OpaqueClientLoginState,
  ke2B64: string,
): Promise<{ ke3B64: string; muk: Uint8Array }> {
  const { ke3, muk, sessionKey } = await opaqueClientFinishLogin(state, b64uDecode(ke2B64));
  sessionKey.fill(0);
  return { ke3B64: b64uEncode(ke3), muk };
}

/**
 * Open one of this login's own family-key wraps: check who signed it (this login, or the member
 * the server names, by that member's signing key), unwrap it with this login's KEM key, and check
 * the bundle against the family's published vault public key. Returns the raw bundle (64 or 128
 * bytes: standard key, vault seed, then the private pair); the caller zeroizes it.
 */
export async function openFamilyKeyWrap(
  fk: Schemas["FamilyMemberKeyOut"],
  userId: string,
  userKp: XWingKeyPair,
  ownEdPub: Uint8Array,
): Promise<Uint8Array> {
  const aad = familyKeyWrapAad(fk.family_id, userId, fk.key_epoch);
  const wrappedVkBytes = b64uDecode(fk.wrapped_vk);
  if (typeof fk.signature !== "string" || !fk.signature.trim()) {
    throw new Error(`Missing family member key signature for ${fk.family_id}`);
  }
  const sigBytes = b64uDecode(fk.signature.trim());
  if (sigBytes.length !== 64) {
    throw new Error(`Invalid family member key signature for ${fk.family_id}`);
  }
  let verifierPub: Uint8Array;
  if (!fk.signer_user_id || fk.signer_user_id.toLowerCase() === userId.toLowerCase()) {
    verifierPub = ownEdPub;
  } else {
    if (!fk.signer_pub_user_sign || !fk.signer_pub_user_sign.trim()) {
      throw new Error(`Missing signer public key for ${fk.family_id}`);
    }
    verifierPub = b64uDecode(fk.signer_pub_user_sign.trim());
    if (verifierPub.length !== 32) {
      throw new Error(`Invalid signer public key for ${fk.family_id}`);
    }
  }

  let sigValid = await ed25519Verify(
    verifierPub,
    familyKeyWrapSignedMessage(aad, wrappedVkBytes),
    sigBytes,
  );
  if (!sigValid) {
    const sigMsgPipe = concatBytes(
      utf8Bytes(`dm-fmk-sig-v3|${fk.family_id}|${userId}|${fk.key_epoch}|`),
      wrappedVkBytes,
    );
    sigValid = await ed25519Verify(verifierPub, sigMsgPipe, sigBytes);
  }
  if (!sigValid) {
    throw new Error(`Invalid family member key signature for ${fk.family_id}`);
  }

  const raw = await unwrapKeyFromXwing(userKp, wrappedVkBytes, aad);
  if (raw.length !== 128 && raw.length !== 64) {
    raw.fill(0);
    throw new Error(`Invalid unwrapped family member key length (${raw.length}) for ${fk.family_id}`);
  }
  if (fk.pub_vault && fk.pub_vault.trim()) {
    const expectedPubVault = b64uDecode(fk.pub_vault.trim());
    const vaultKp = xwingKeygenDerand(raw.slice(32, 64));
    const derivedPubVault = vaultKp.publicKey;
    zeroizeBytes(vaultKp.seed);
    zeroizeBytes(vaultKp.dkM);
    zeroizeBytes(vaultKp.skX);
    if (!constantTimeEqual(derivedPubVault, expectedPubVault)) {
      raw.fill(0);
      throw new Error(`Vault public key mismatch for ${fk.family_id}`);
    }
  }
  return raw;
}

/** Per login, the highest key epoch adopted for each family on this browser. Ids and numbers
 *  only, so it is NOT cleared at sign-out: a server cannot hand a later sign-in a key the family
 *  rotated away from. TWIN: Android/iOS VaultCustody `keyEpochFloor`. */
export const KEY_EPOCH_FLOOR_PREFIX = "dm:tno:key_epoch_floor:v1:";

function readKeyEpochFloors(userId: string): Record<string, number> {
  try {
    const raw = typeof localStorage !== "undefined"
      ? localStorage.getItem(KEY_EPOCH_FLOOR_PREFIX + userId.toLowerCase())
      : null;
    const parsed: unknown = raw ? JSON.parse(raw) : null;
    if (!parsed || typeof parsed !== "object") return {};
    return Object.fromEntries(
      Object.entries(parsed as Record<string, unknown>).filter(
        (e): e is [string, number] => Number.isSafeInteger(e[1]),
      ),
    );
  } catch {
    return {};
  }
}

function raiseKeyEpochFloors(userId: string, bundles: VaultKeyBundle[]): void {
  const floors = readKeyEpochFloors(userId);
  for (const b of bundles) {
    const k = b.familyId.toLowerCase();
    floors[k] = Math.max(floors[k] ?? 0, b.keyEpoch);
  }
  try {
    localStorage.setItem(KEY_EPOCH_FLOOR_PREFIX + userId.toLowerCase(), JSON.stringify(floors));
  } catch {
    /* blocked storage: the held bundle still guards this page */
  }
}

/** Hold the keys this page made for a key change, once the server says the family has them. */
export async function adoptChangedFamilyKeys(userId: string, bundle: VaultKeyBundle): Promise<void> {
  await storeVaultBundles([bundle]);
  raiseKeyEpochFloors(userId, [bundle]);
}

/**
 * Seal new family keys for the one request that carries them (`new_keys`), like the grant header
 * of that same request: bound to its bearer token, method and path.
 */
export async function sealNewFamilyKeys(params: {
  epoch: SignedGrantEpochWire;
  bundle: VaultKeyBundle;
  bearerToken: string;
  familyId: string;
}): Promise<string> {
  const { issuerPk } = await ensureServerKeysPinned({ epoch: params.epoch });
  // Names the request the seal is bound to; nothing is sent here.
  const [method, path] = ["POST", `/families/${params.familyId}/key-change`];
  return sealVaultGrant({
    epoch: params.epoch,
    bundle: params.bundle,
    bearerToken: params.bearerToken,
    method,
    path,
    timestamp: Math.max(0, Math.floor(Date.now() / 1000) + fallbackClockSkewSec),
    pinnedIssuerPublicKey: issuerPk,
  });
}

/**
 * Open this login's family keys from `GET /auth/vault-keys` and hold them. With `onlyFamily` it
 * refreshes that ONE family (the answer to a 428 `vault_key_epoch_mismatch`, `api.ts`): every
 * other family's held bundle is left exactly as it is.
 *
 * A bundle is taken at the epoch its wrap is bound to (`openFamilyKeyWrap` checks the signature
 * and unwraps under `familyKeyWrapAad(family, user, key_epoch)`), and never at an epoch LOWER
 * than the one already held for that family: such a wrap is dropped and the held bundle stays.
 *
 * One family whose wrap does not open (or fails any of those checks) never blocks the others:
 * nothing of it is adopted, and `familyKeyState` answers `unreadable` for it unless a bundle at
 * that epoch is already held. A failure of the login's OWN keys still fails the whole unlock.
 */
export async function unlockFromVaultKeys(
  vaultKeys: Schemas["VaultKeysOut"],
  muk?: Uint8Array | null,
  opts: { onlyFamily?: string } = {},
): Promise<number> {
  const unlocked: VaultKeyBundle[] = [];
  const refused: { familyId: string; keyEpoch: number }[] = [];
  let journalForReload: Uint8Array | null = null;
  const only = opts.onlyFamily?.toLowerCase();
  const wanted = (familyId: string) => !only || familyId.toLowerCase() === only;
  try {
    notePendingFamilyKeys(vaultKeys);
    const epoch = parseSignedEpoch(vaultKeys.vault_epoch);

    // Unwrapped demo keys are taken only in a demo session this tab started, never for a login
    // the OPAQUE flow opened, and never for a family this answer also wraps to the login: a
    // server must not swap a real family's keys for ones it knows.
    const wrapped = new Set((vaultKeys.family_keys ?? []).map((k) => k.family_id.toLowerCase()));
    const demoAllowed = isDemoSession() && !isOpaqueSession(vaultKeys.user_id);
    const demo = demoAllowed ? (vaultKeys.demo_bundles ?? []) : [];
    for (const d of demo.filter((b) => wanted(b.family_id) && !wrapped.has(b.family_id.toLowerCase()))) {
      unlocked.push({
        familyId: d.family_id,
        keyEpoch: d.key_epoch,
        dkStandard: b64uDecode(d.dk_standard),
        dkPrivate: d.dk_private ? b64uDecode(d.dk_private) : null,
        privVaultSeed: d.priv_vault_seed ? b64uDecode(d.priv_vault_seed) : null,
        privVaultPrivateSeed: d.priv_vault_private_seed
          ? b64uDecode(d.priv_vault_private_seed)
          : null,
      });
    }

    if (muk && vaultKeys.wrapped_user_keys) {
      const { xwingSeed, ed25519Seed } = await unwrapUserPrivateBundle(
        muk,
        b64uDecode(vaultKeys.wrapped_user_keys),
        vaultKeys.user_id,
      );
      let userKp: ReturnType<typeof xwingKeygenDerand>;
      let ownEdPub: Uint8Array;
      try {
        userKp = xwingKeygenDerand(xwingSeed);
        ownEdPub = await ed25519PublicKeyFromSeed(ed25519Seed);
        const vkJournal = vaultKeys.wrapped_vk_journal
          ? await unwrapVkJournal(muk, b64uDecode(vaultKeys.wrapped_vk_journal), vaultKeys.user_id)
          : await deriveFallbackVkJournal(xwingSeed, vaultKeys.user_id);
        try {
          await storeJournalKey(vaultKeys.user_id, vkJournal, { persistReload: false });
          journalForReload = new Uint8Array(vkJournal);
        } finally {
          vkJournal.fill(0);
        }
      } finally {
        xwingSeed.fill(0);
        ed25519Seed.fill(0);
      }

      try {
        if (vaultKeys.pub_user_sign && vaultKeys.pub_user_sign.trim()) {
          const serverEdPub = b64uDecode(vaultKeys.pub_user_sign.trim());
          if (!constantTimeEqual(serverEdPub, ownEdPub)) {
            throw new Error("User signing public key mismatch");
          }
        }

        for (const fk of (vaultKeys.family_keys ?? []).filter((k) => wanted(k.family_id))) {
          let raw: Uint8Array;
          try {
            raw = await openFamilyKeyWrap(fk, vaultKeys.user_id, userKp, ownEdPub);
          } catch {
            refused.push({ familyId: fk.family_id, keyEpoch: fk.key_epoch });
            continue;
          }
          try {
            const dkStandard = raw.slice(0, 32);
            const privVaultSeed = raw.slice(32, 64);
            if (raw.length === 128) {
              unlocked.push({
                familyId: fk.family_id,
                keyEpoch: fk.key_epoch,
                dkStandard,
                privVaultSeed,
                dkPrivate: raw.slice(64, 96),
                privVaultPrivateSeed: raw.slice(96, 128),
              });
            } else {
              unlocked.push({
                familyId: fk.family_id,
                keyEpoch: fk.key_epoch,
                dkStandard,
                privVaultSeed,
                dkPrivate: null,
                privVaultPrivateSeed: null,
              });
            }
          } finally {
            raw.fill(0);
          }
        }
      } finally {
        zeroizeBytes(userKp.seed);
        zeroizeBytes(userKp.dkM);
        zeroizeBytes(userKp.skX);
      }
    } else if (muk && vaultKeys.wrapped_vk_journal) {
      const vkJournal = await unwrapVkJournal(
        muk,
        b64uDecode(vaultKeys.wrapped_vk_journal),
        vaultKeys.user_id,
      );
      try {
        await storeJournalKey(vaultKeys.user_id, vkJournal, { persistReload: false });
        journalForReload = new Uint8Array(vkJournal);
      } finally {
        vkJournal.fill(0);
      }
    }

    // No rollback: a wrap older than the bundle already held, or than the highest epoch this
    // login ever adopted for the family on this browser (kept across sign-out), is never adopted.
    // A one-family refresh takes only keys newer than the held ones. TWIN: Android and iOS.
    const floors = readKeyEpochFloors(vaultKeys.user_id);
    for (let i = unlocked.length - 1; i >= 0; i--) {
      const held = await heldKeyEpoch(unlocked[i].familyId);
      const floor = Math.max(held ?? 0, floors[unlocked[i].familyId.toLowerCase()] ?? 0);
      if (!Number.isSafeInteger(unlocked[i].keyEpoch) || unlocked[i].keyEpoch < floor ||
        (only && held !== null && unlocked[i].keyEpoch <= held)) {
        refused.push({ familyId: unlocked[i].familyId, keyEpoch: unlocked[i].keyEpoch });
        wipeBundle(unlocked[i]);
        unlocked.splice(i, 1);
      }
    }
    const unreadable = new Map(unreadableFamilyKeys);
    for (const b of unlocked) unreadable.delete(b.familyId.toLowerCase());
    for (const r of refused) {
      const held = await heldKeyEpoch(r.familyId);
      if (held === null || !(held >= r.keyEpoch)) unreadable.set(r.familyId.toLowerCase(), r.keyEpoch);
    }
    if (unlocked.length > 0) {
      await storeVaultBundles(unlocked, epoch, { persistReload: false });
      raiseKeyEpochFloors(vaultKeys.user_id, unlocked);
    } else if (epoch) {
      await cacheVaultEpoch(epoch);
    }
    publishFamilyKeyStates(new Map(pendingFamilyKeys), unreadable);
    // A one-family refresh that opened nothing changes nothing that is held.
    if (unlocked.length > 0 || journalForReload) {
      await persistReloadShare(
        unlocked,
        journalForReload ? [[vaultKeys.user_id, journalForReload]] : [],
        fallbackEpoch,
      );
    }
    return unlocked.length;
  } finally {
    journalForReload?.fill(0);
    for (const b of unlocked) wipeBundle(b);
    if (muk) muk.fill(0);
  }
}

export async function buildSecretKeyRebind(params: {
  oldMuk: Uint8Array;
  password: string;
  email: string;
  newSecretKey: string;
  blindScalar: bigint;
  evaluatedElementB64: string;
  serverPublicKeyB64: string;
  credVersion: number;
  vaultKeys: Schemas["VaultKeysOut"];
  ksf?: OpaqueKsf;
}): Promise<{
  opaque_record: string;
  cred_version: number;
  wrapped_user_keys: string;
  wrapped_vk_journal: string;
  has_secret_key: boolean;
  newMuk: Uint8Array;
}> {
  if (!params.vaultKeys.wrapped_user_keys) {
    throw new Error("Account has no TNO v3 user key bundle to re-wrap.");
  }
  const { xwingSeed, ed25519Seed } = await unwrapUserPrivateBundle(
    params.oldMuk,
    b64uDecode(params.vaultKeys.wrapped_user_keys),
    params.vaultKeys.user_id,
  );
  const vkJournal = params.vaultKeys.wrapped_vk_journal
    ? await unwrapVkJournal(
        params.oldMuk,
        b64uDecode(params.vaultKeys.wrapped_vk_journal),
        params.vaultKeys.user_id,
      )
    : await deriveFallbackVkJournal(xwingSeed, params.vaultKeys.user_id);

  let newMuk: Uint8Array | null = null;
  try {
    const { registrationRecord, muk } = await opaqueClientFinishRegistration({
      password: params.password,
      blindScalar: params.blindScalar,
      evaluatedElement: b64uDecode(params.evaluatedElementB64),
      serverPublicKey: b64uDecode(params.serverPublicKeyB64),
      userIdentity: params.email.trim().toLowerCase(),
      secretKey: params.newSecretKey.trim(),
      ksf: params.ksf,
    });
    newMuk = muk;
    const wrappedUser = await wrapUserPrivateBundle({
      muk: newMuk,
      xwingSeed,
      ed25519Seed,
      userId: params.vaultKeys.user_id,
    });
    const wrappedJournal = await wrapVkJournal({
      muk: newMuk,
      vkJournal,
      userId: params.vaultKeys.user_id,
    });
    return {
      opaque_record: b64uEncode(registrationRecord),
      cred_version: params.credVersion,
      wrapped_user_keys: b64uEncode(wrappedUser),
      wrapped_vk_journal: b64uEncode(wrappedJournal),
      has_secret_key: true,
      newMuk: new Uint8Array(newMuk),
    };
  } finally {
    params.oldMuk.fill(0);
    if (newMuk) newMuk.fill(0);
    xwingSeed.fill(0);
    ed25519Seed.fill(0);
    vkJournal.fill(0);
  }
}

/** The credential fields every account ceremony sends in place of a password: the OPAQUE record,
 *  the public keys and the private keys wrapped under the password-derived key. */
export type OpaqueCredentialBody = Pick<
  Schemas["OpaqueInviteFinishIn"],
  "opaque_record" | "has_secret_key" | "pub_user_kem" | "pub_user_sign" | "wrapped_user_keys" | "wrapped_vk_journal"
>;

export interface BuiltOpaqueCredential {
  body: OpaqueCredentialBody;
  /** The password-derived key for the new record. */
  muk: Uint8Array;
  xwingSeed: Uint8Array;
  ed25519Seed: Uint8Array;
  pubUserKem: Uint8Array;
  vkJournal: Uint8Array;
  /** Zeroize every secret this holds; call it when the ceremony ends, however it ends. */
  wipe(): void;
}

/**
 * Finish an OPAQUE registration for `userId` in this browser and wrap the login's private keys
 * and journal key under the new password-derived key. `keep` carries an existing key pair and
 * journal key forward (a password change: only the wraps change); without it a fresh key pair
 * and journal key are minted (a new login, or a reset that lost the old password-derived key).
 * The password is an input to the exchange only: nothing this returns contains it.
 */
export async function buildOpaqueCredential(params: {
  password: string;
  secretKey?: string | null;
  email: string;
  userId: string;
  blindScalar: bigint;
  evaluatedElementB64: string;
  serverPublicKeyB64: string;
  keep?: { xwingSeed: Uint8Array; ed25519Seed: Uint8Array; vkJournal: Uint8Array };
  ksf?: OpaqueKsf;
}): Promise<BuiltOpaqueCredential> {
  const { registrationRecord, muk, exportKey } = await opaqueClientFinishRegistration({
    password: params.password,
    blindScalar: params.blindScalar,
    evaluatedElement: b64uDecode(params.evaluatedElementB64),
    serverPublicKey: b64uDecode(params.serverPublicKeyB64),
    userIdentity: params.email.trim().toLowerCase(),
    secretKey: params.secretKey,
    ksf: params.ksf,
  });
  exportKey.fill(0);
  const xwingSeed = params.keep ? new Uint8Array(params.keep.xwingSeed) : crypto.getRandomValues(new Uint8Array(32));
  const ed25519Seed = params.keep ? new Uint8Array(params.keep.ed25519Seed) : crypto.getRandomValues(new Uint8Array(32));
  const vkJournal = params.keep ? new Uint8Array(params.keep.vkJournal) : crypto.getRandomValues(new Uint8Array(32));
  const wipe = () => {
    muk.fill(0);
    xwingSeed.fill(0);
    ed25519Seed.fill(0);
    vkJournal.fill(0);
  };
  try {
    const kp = xwingKeygenDerand(xwingSeed);
    const pubUserKem = new Uint8Array(kp.publicKey);
    zeroizeBytes(kp.seed);
    zeroizeBytes(kp.dkM);
    zeroizeBytes(kp.skX);
    const edPub = await ed25519PublicKeyFromSeed(ed25519Seed);
    const wrappedUser = await wrapUserPrivateBundle({ muk, xwingSeed, ed25519Seed, userId: params.userId });
    const wrappedJournal = await wrapVkJournal({ muk, vkJournal, userId: params.userId });
    return {
      body: {
        opaque_record: b64uEncode(registrationRecord),
        has_secret_key: Boolean(params.secretKey && params.secretKey.trim()),
        pub_user_kem: b64uEncode(pubUserKem),
        pub_user_sign: b64uEncode(edPub),
        wrapped_user_keys: b64uEncode(wrappedUser),
        wrapped_vk_journal: b64uEncode(wrappedJournal),
      },
      muk,
      xwingSeed,
      ed25519Seed,
      pubUserKem,
      vkJournal,
      wipe,
    };
  } catch (err) {
    wipe();
    throw err;
  }
}

/**
 * Wrap a family key bundle to one member's public KEM key and sign the wrap with the sharer's
 * signing key, exactly as sign-up does for the owner's own wrap: AAD
 * `fmk:v3:<family>:<member>:<epoch>`, signature over `dm-fmk-sig-v3|<aad>|<wrapped>`.
 */
export async function sealFamilyKeyToMember(params: {
  recipientPubKem: Uint8Array;
  bundle: Uint8Array;
  familyId: string;
  userId: string;
  keyEpoch: number;
  signerEd25519Seed: Uint8Array;
}): Promise<{ wrappedVk: Uint8Array; signature: Uint8Array }> {
  const aad = familyKeyWrapAad(params.familyId, params.userId, params.keyEpoch);
  const wrappedVk = await wrapKeyToXwing(params.recipientPubKem, params.bundle, aad);
  const signature = await ed25519Sign(
    params.signerEd25519Seed,
    familyKeyWrapSignedMessage(aad, wrappedVk),
  );
  return { wrappedVk, signature };
}

/** Open this login's private keys with the current password-derived key. The caller zeroizes. */
export async function openUserKeys(
  vaultKeys: Schemas["VaultKeysOut"],
  muk: Uint8Array,
): Promise<{ xwingSeed: Uint8Array; ed25519Seed: Uint8Array; vkJournal: Uint8Array }> {
  if (!vaultKeys.wrapped_user_keys) throw new Error("This account has no wrapped key bundle.");
  const { xwingSeed, ed25519Seed } = await unwrapUserPrivateBundle(
    muk,
    b64uDecode(vaultKeys.wrapped_user_keys),
    vaultKeys.user_id,
  );
  const vkJournal = vaultKeys.wrapped_vk_journal
    ? await unwrapVkJournal(muk, b64uDecode(vaultKeys.wrapped_vk_journal), vaultKeys.user_id)
    : await deriveFallbackVkJournal(xwingSeed, vaultKeys.user_id);
  // Copies: the unwrap returns views over one buffer.
  const out = {
    xwingSeed: new Uint8Array(xwingSeed),
    ed25519Seed: new Uint8Array(ed25519Seed),
    vkJournal: new Uint8Array(vkJournal),
  };
  xwingSeed.fill(0);
  ed25519Seed.fill(0);
  vkJournal.fill(0);
  return out;
}

export { unsealTier1FromRecoveryRelease };
