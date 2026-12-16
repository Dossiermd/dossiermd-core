/**
 * Device-sealed outward sharing: the envelope, its keys and the password layer (ADR-0061).
 *
 * Twin: Android `security/OutwardSeal.kt` ↔ iOS `Security/OutwardSeal.swift` ↔ the Python
 * reference `app/security/outward_seal.py`. All four read `tests/fixtures/outward_sharing_v1.json`
 * (the flags byte is part of the content-key `info`).
 *
 * The member's device seals every outward copy; the server stores the envelope and reads only
 * its 40-byte header. The link key (`k`) and the password never leave the device except in the
 * URL fragment the person copies: nothing here sends, logs or stores them.
 */
import { argon2idAsync } from "@noble/hashes/argon2.js";
import {
  aesGcmDecrypt,
  aesGcmEncrypt,
  b64uDecode,
  b64uEncode,
  bytesToHex,
  bytesToUtf8,
  concatBytes,
  hkdfSha256,
  recoveryContactHash,
  sha256,
  unwrapKeyFromXwing,
  utf8Bytes,
  wrapKeyToXwing,
  zeroizeBytes,
} from "./tnoCrypto";

export const MAGIC = utf8Bytes("DMOS");
export const ENVELOPE_VERSION = 0x01;
export const HEADER_LEN = 40;
export const NONCE_LEN = 12;
export const TAG_LEN = 16;
export const MIN_ENVELOPE_LEN = HEADER_LEN + NONCE_LEN + TAG_LEN;
export const KEY_LEN = 32;
export const SALT_LEN = 16;
export const AAD_PREFIX = utf8Bytes("dm-outward-v1");

export type OutwardPurpose = "report" | "document" | "schedule" | "emergency";

export const PURPOSE_CODES: Readonly<Record<OutwardPurpose, number>> = {
  report: 0x01,
  document: 0x02,
  schedule: 0x03,
  emergency: 0x04,
};
const PURPOSE_NAMES = new Map<number, OutwardPurpose>(
  (Object.entries(PURPOSE_CODES) as [OutwardPurpose, number][]).map(([n, c]) => [c, n]),
);

export const FLAG_LINK_KEY = 0x01;
export const FLAG_PASSWORD = 0x02;

/** Which key mixes each purpose may use. */
export const ALLOWED_FLAGS: Readonly<Record<OutwardPurpose, readonly number[]>> = {
  report: [FLAG_LINK_KEY, FLAG_LINK_KEY | FLAG_PASSWORD],
  document: [FLAG_LINK_KEY, FLAG_LINK_KEY | FLAG_PASSWORD],
  schedule: [FLAG_PASSWORD],
  emergency: [FLAG_LINK_KEY],
};

export const PASSWORD_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789";
export const PASSWORD_LENGTH = 12;
export const KDF_PARAMS = "argon2id-19456-2-1";
export const ARGON2 = { memoryKib: 19456, timeCost: 2, parallelism: 1, hashLen: 32 } as const;

export const SLOT_STANDARD = 0x01;
export const SLOT_PRIVATE = 0x02;

/** An envelope header or body that must not be opened, or a key mix that does not fit. */
export class OutwardSealError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "OutwardSealError";
  }
}

/** A prepare answer that does not match what this device asked for (`checkPreparedTargets`):
 *  nothing was read, sealed or uploaded. Shown as `OUTWARD_SCOPE_MISMATCH`. */
export class PreparedMismatchError extends OutwardSealError {
  constructor(why: string) {
    super(`prepare answer refused: ${why}`);
    this.name = "PreparedMismatchError";
  }
}

// --- uuid bytes ---------------------------------------------------------------------------

const UUID_RE = /^[0-9a-f]{8}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{12}$/i;

export function uuidBytes(id: string): Uint8Array {
  if (!UUID_RE.test(id)) throw new OutwardSealError("not a uuid");
  const hex = id.replace(/-/g, "").toLowerCase();
  const out = new Uint8Array(16);
  for (let i = 0; i < 16; i++) out[i] = parseInt(hex.slice(2 * i, 2 * i + 2), 16);
  return out;
}

export function uuidFromBytes(b: Uint8Array): string {
  const h = bytesToHex(b);
  return `${h.slice(0, 8)}-${h.slice(8, 12)}-${h.slice(12, 16)}-${h.slice(16, 20)}-${h.slice(20)}`;
}

// --- what a prepare may name ---------------------------------------------------------------

/** The parts of a prepare answer the device checks before it reads or seals anything. */
export interface PreparedTargets {
  /** What the server reserved, its person and its owning ids (echoed so the device can check). */
  purpose?: string | null;
  member_id?: string | null;
  schedule_id?: string | null;
  grant_id?: string | null;
  blob_id: string;
  blob_ids?: string[] | null;
  document_ids?: string[] | null;
  link_id?: string | null;
  run_id?: string | null;
  epoch?: number | null;
  report?: unknown;
}

/** What this device asked to share. */
export type PreparedExpectation =
  /** `sections`: the sections asked for; null or absent = the server's defaults (unchecked). */
  | { kind: "report"; memberId: string; sections?: readonly string[] | null }
  | { kind: "schedule"; scheduleId: string; memberId?: string }
  | { kind: "emergency"; grantId: string; memberId?: string }
  | { kind: "document"; documentId: string; memberId?: string }
  | { kind: "collection"; documentIds: readonly string[]; memberId?: string };

const EXPECTED_PURPOSE: Record<PreparedExpectation["kind"], OutwardPurpose> = {
  report: "report",
  schedule: "schedule",
  emergency: "emergency",
  document: "document",
  collection: "document",
};

const canonicalId = (id: string): string => uuidFromBytes(uuidBytes(id));

/**
 * The server never chooses what is shared: a prepare answer that names anything other than
 * what this device asked for is refused BEFORE any file is read or sealed (twin: Android
 * `OutwardSeal.checkPreparedTargets` ↔ iOS `OutwardSeal.checkPreparedTargets`). A single
 * document must come back as exactly `[documentId]` with one blob; a collection as exactly the
 * membership the person was shown (same set, same count, no duplicates), one blob per file; a
 * report, run or snapshot as one blob with its own handle (link, run or epoch) and a report.
 * Returns the blob ids paired with the document ids in the server's order.
 */
export function checkPreparedTargets(
  prepared: PreparedTargets,
  expect: PreparedExpectation,
): { blobIds: string[]; documentIds: string[] } {
  const refuse = (why: string): never => {
    throw new PreparedMismatchError(why);
  };
  let blobIds: string[];
  let documentIds: string[];
  try {
    blobIds = (prepared.blob_ids?.length ? prepared.blob_ids : [prepared.blob_id]).map(canonicalId);
    documentIds = (prepared.document_ids ?? []).map(canonicalId);
  } catch {
    return refuse("malformed id");
  }
  if (new Set(blobIds).size !== blobIds.length) refuse("duplicate blob");
  // The echo: the purpose, the person and the owning ids must be exactly what was asked, and
  // an id that belongs to another kind of copy must be absent.
  if (prepared.purpose !== EXPECTED_PURPOSE[expect.kind]) refuse("purpose mismatch");
  const sameId = (got: string | null | undefined, want: string): boolean => {
    try {
      return !!got && canonicalId(got) === canonicalId(want);
    } catch {
      return false;
    }
  };
  if (expect.memberId !== undefined && !sameId(prepared.member_id, expect.memberId)) refuse("person mismatch");
  if (expect.kind === "schedule") {
    if (!sameId(prepared.schedule_id, expect.scheduleId)) refuse("schedule mismatch");
  } else if (prepared.schedule_id != null || prepared.run_id != null) {
    refuse("unexpected run");
  }
  if (expect.kind === "emergency") {
    if (!sameId(prepared.grant_id, expect.grantId)) refuse("grant mismatch");
  } else if (prepared.grant_id != null || prepared.epoch != null) {
    refuse("unexpected grant");
  }
  if ((expect.kind === "schedule" || expect.kind === "emergency") && prepared.link_id != null) refuse("unexpected link");
  if (!blobIds.includes(canonicalId(prepared.blob_id))) refuse("blob mismatch");
  switch (expect.kind) {
    case "report":
      if (!prepared.link_id || !prepared.report || blobIds.length !== 1 || documentIds.length) refuse("not a report");
      // A report never carries more sections than were asked for (twin: Android
      // `PreparedExpectation.Report(memberId, sections)`); an answer without a readable list refuses.
      if (expect.sections != null) {
        const got = (prepared.report as { sections?: unknown } | null)?.sections;
        if (!Array.isArray(got) || got.some((k) => typeof k !== "string" || !expect.sections!.includes(k))) {
          refuse("sections mismatch");
        }
      }
      break;
    case "schedule":
      if (!prepared.run_id || !prepared.report || blobIds.length !== 1 || documentIds.length) refuse("not a run");
      break;
    case "emergency":
      if (prepared.epoch == null || !prepared.report || blobIds.length !== 1 || documentIds.length) refuse("not a snapshot");
      break;
    case "document":
      if (!prepared.link_id || blobIds.length !== 1 || documentIds.length !== 1 || documentIds[0] !== canonicalId(expect.documentId)) {
        refuse("not this document");
      }
      break;
    case "collection": {
      if (!prepared.link_id) refuse("no link");
      const shown = expect.documentIds.map(canonicalId);
      const shownSet = new Set(shown);
      if (
        documentIds.length === 0 ||
        documentIds.length !== shown.length ||
        shownSet.size !== shown.length ||
        new Set(documentIds).size !== documentIds.length ||
        documentIds.some((id) => !shownSet.has(id)) ||
        blobIds.length !== documentIds.length
      ) {
        refuse("not this collection");
      }
      break;
    }
  }
  return { blobIds, documentIds };
}

function blobIdHex(id: string): string {
  return bytesToHex(uuidBytes(id));
}

function randomBytes(n: number): Uint8Array {
  return crypto.getRandomValues(new Uint8Array(n));
}

// --- password layer ----------------------------------------------------------

/** Drop ASCII spaces and hyphens, uppercase ASCII; null for any other character or an empty
 *  result. Length is not checked (a wrong length is simply a wrong password). */
export function normPassword(pw: string): string | null {
  let out = "";
  for (const ch of pw) {
    if (ch === " " || ch === "-") continue;
    const up = ch >= "a" && ch <= "z" ? ch.toUpperCase() : ch;
    if (!PASSWORD_ALPHABET.includes(up) || up.length !== 1) return null;
    out += up;
  }
  return out || null;
}

/** 12 symbols from the alphabet (unbiased), shown as three groups of four. */
export function generateSharePassword(): string {
  const n = PASSWORD_ALPHABET.length;
  const limit = 256 - (256 % n);
  let raw = "";
  while (raw.length < PASSWORD_LENGTH) {
    for (const b of randomBytes(32)) {
      if (b < limit && raw.length < PASSWORD_LENGTH) raw += PASSWORD_ALPHABET[b % n];
    }
  }
  return `${raw.slice(0, 4)}-${raw.slice(4, 8)}-${raw.slice(8, 12)}`;
}

export interface PasswordKeys {
  pwMaster: Uint8Array;
  pwRoot: Uint8Array;
  auth: Uint8Array;
  verifier: Uint8Array;
}

/** Argon2id (19,456 KiB, t=2, p=1) then HKDF to `pw_root` and `auth`; `verifier = SHA-256(auth)`.
 *  Heavy: the public pages run it through `workers/outwardKdfWorker.ts`. */
export async function passwordKeys(password: string, salt: Uint8Array): Promise<PasswordKeys> {
  const normed = normPassword(password);
  if (normed === null) throw new OutwardSealError("password has characters outside the share alphabet");
  if (salt.length !== SALT_LEN) throw new OutwardSealError("salt must be 16 bytes");
  const pwMaster = await argon2idAsync(utf8Bytes(normed), salt, {
    t: ARGON2.timeCost,
    m: ARGON2.memoryKib,
    p: ARGON2.parallelism,
    dkLen: ARGON2.hashLen,
  });
  const pwRoot = await hkdfSha256(pwMaster, null, utf8Bytes("dm-outward-pw-root-v1"), KEY_LEN);
  const auth = await hkdfSha256(pwMaster, null, utf8Bytes("dm-outward-pw-auth-v1"), KEY_LEN);
  return { pwMaster, pwRoot, auth, verifier: await sha256(auth) };
}

/** Only `argon2id-19456-2-1` is understood; anything else is refused before any work. */
export function supportedKdfParams(params: string | null | undefined): boolean {
  return params === KDF_PARAMS;
}

// --- content key and envelope ---------------------------------------------

export function flagsFor(keys: { kLink?: Uint8Array | null; pwRoot?: Uint8Array | null }): number {
  return (keys.kLink ? FLAG_LINK_KEY : 0) | (keys.pwRoot ? FLAG_PASSWORD : 0);
}

export async function deriveCek(params: {
  purpose: OutwardPurpose;
  blobId: string;
  blobSalt: Uint8Array;
  kLink?: Uint8Array | null;
  pwRoot?: Uint8Array | null;
}): Promise<Uint8Array> {
  const flags = flagsFor(params);
  if (!(params.purpose in PURPOSE_CODES) || !ALLOWED_FLAGS[params.purpose].includes(flags)) {
    throw new OutwardSealError("key mix not allowed for this purpose");
  }
  if ((params.kLink && params.kLink.length !== KEY_LEN) || (params.pwRoot && params.pwRoot.length !== KEY_LEN)) {
    throw new OutwardSealError("keys are 32 bytes");
  }
  if (params.blobSalt.length !== SALT_LEN) throw new OutwardSealError("blob salt must be 16 bytes");
  const ikm = concatBytes(params.kLink ?? new Uint8Array(0), params.pwRoot ?? new Uint8Array(0));
  const info = utf8Bytes(
    `dm-outward-cek-v1|${params.purpose}|${flags.toString(16).padStart(2, "0")}|${blobIdHex(params.blobId)}`,
  );
  try {
    return await hkdfSha256(ikm, params.blobSalt, info, KEY_LEN);
  } finally {
    zeroizeBytes(ikm);
  }
}

export function buildHeader(params: {
  purpose: OutwardPurpose;
  flags: number;
  blobId: string;
  blobSalt: Uint8Array;
}): Uint8Array {
  return concatBytes(
    MAGIC,
    new Uint8Array([ENVELOPE_VERSION, PURPOSE_CODES[params.purpose], params.flags, 0x00]),
    uuidBytes(params.blobId),
    params.blobSalt,
  );
}

export interface EnvelopeHeader {
  purpose: OutwardPurpose;
  flags: number;
  blobId: string;
  blobSalt: Uint8Array;
}

/** Bytes 0–39 of an envelope, checked (magic, version, purpose, flags, reserved byte). */
export function parseHeader(envelope: Uint8Array): EnvelopeHeader {
  if (envelope.length < MIN_ENVELOPE_LEN) throw new OutwardSealError("envelope too short");
  for (let i = 0; i < 4; i++) if (envelope[i] !== MAGIC[i]) throw new OutwardSealError("bad magic");
  if (envelope[4] !== ENVELOPE_VERSION) throw new OutwardSealError("unknown version");
  const purpose = PURPOSE_NAMES.get(envelope[5]);
  if (!purpose) throw new OutwardSealError("unknown purpose");
  const flags = envelope[6];
  if (!ALLOWED_FLAGS[purpose].includes(flags)) throw new OutwardSealError("flags not allowed for this purpose");
  if (envelope[7] !== 0) throw new OutwardSealError("reserved byte set");
  return {
    purpose,
    flags,
    blobId: uuidFromBytes(envelope.subarray(8, 24)),
    blobSalt: envelope.slice(24, 40),
  };
}

export interface FrameMeta {
  v: 1;
  as_of: string;
  content_type: string;
  filename: string | null;
  subject_label: string | null;
}

/** The frame's meta, serialised the one way every client does: these keys in this order. */
export function metaJson(params: {
  asOf: string;
  contentType: string;
  filename: string | null;
  subjectLabel: string | null;
}): Uint8Array {
  const meta: FrameMeta = {
    v: 1,
    as_of: params.asOf,
    content_type: params.contentType,
    filename: params.filename,
    subject_label: params.subjectLabel,
  };
  return utf8Bytes(JSON.stringify(meta));
}

export function frame(meta: Uint8Array, body: Uint8Array): Uint8Array {
  const len = new Uint8Array(4);
  new DataView(len.buffer).setUint32(0, meta.length, false);
  return concatBytes(len, meta, body);
}

export function unframe(plaintext: Uint8Array): { meta: FrameMeta; body: Uint8Array } {
  if (plaintext.length < 4) throw new OutwardSealError("frame too short");
  const metaLen = new DataView(plaintext.buffer, plaintext.byteOffset, 4).getUint32(0, false);
  if (4 + metaLen > plaintext.length) throw new OutwardSealError("frame meta overruns");
  let meta: unknown;
  try {
    meta = JSON.parse(bytesToUtf8(plaintext.subarray(4, 4 + metaLen)));
  } catch {
    throw new OutwardSealError("unknown frame meta");
  }
  if (!meta || typeof meta !== "object" || (meta as { v?: unknown }).v !== 1) {
    throw new OutwardSealError("unknown frame meta");
  }
  return { meta: meta as FrameMeta, body: plaintext.subarray(4 + metaLen) };
}

export async function sealEnvelope(params: {
  purpose: OutwardPurpose;
  blobId: string;
  plaintext: Uint8Array;
  kLink?: Uint8Array | null;
  pwRoot?: Uint8Array | null;
  blobSalt?: Uint8Array;
  nonce?: Uint8Array;
}): Promise<Uint8Array> {
  const salt = params.blobSalt ?? randomBytes(SALT_LEN);
  const iv = params.nonce ?? randomBytes(NONCE_LEN);
  const flags = flagsFor(params);
  const cek = await deriveCek({ ...params, blobSalt: salt });
  try {
    const header = buildHeader({ purpose: params.purpose, flags, blobId: params.blobId, blobSalt: salt });
    const ct = await aesGcmEncrypt(cek, iv, params.plaintext, concatBytes(AAD_PREFIX, header));
    return concatBytes(header, iv, ct);
  } finally {
    zeroizeBytes(cek);
  }
}

/** What the caller already knows about the copy, checked against the header BEFORE any key
 *  work: a header that disagrees is refused, never opened. */
export interface EnvelopeExpectation {
  purpose: OutwardPurpose;
  flags?: number;
  blobId?: string;
}

export async function openEnvelope(
  envelope: Uint8Array,
  keys: { kLink?: Uint8Array | null; pwRoot?: Uint8Array | null },
  expect?: EnvelopeExpectation,
): Promise<Uint8Array> {
  const head = parseHeader(envelope);
  if (expect) {
    if (head.purpose !== expect.purpose) throw new OutwardSealError("purpose does not match");
    if (expect.flags !== undefined && head.flags !== expect.flags) throw new OutwardSealError("flags do not match");
    if (expect.blobId !== undefined && head.blobId !== uuidFromBytes(uuidBytes(expect.blobId))) {
      throw new OutwardSealError("blob id does not match");
    }
  }
  if (head.flags !== flagsFor(keys)) throw new OutwardSealError("key mix does not match the envelope");
  const cek = await deriveCek({ purpose: head.purpose, blobId: head.blobId, blobSalt: head.blobSalt, ...keys });
  try {
    return await aesGcmDecrypt(
      cek,
      envelope.subarray(HEADER_LEN, HEADER_LEN + NONCE_LEN),
      envelope.subarray(HEADER_LEN + NONCE_LEN),
      concatBytes(AAD_PREFIX, envelope.subarray(0, HEADER_LEN)),
    );
  } catch (err) {
    if (err instanceof OutwardSealError) throw err;
    throw new OutwardSealError("envelope does not open");
  } finally {
    zeroizeBytes(cek);
  }
}

// --- values sealed under a family key -----------------------------------------------

export function scheduleKeyAad(familyId: string, scheduleId: string): Uint8Array {
  return utf8Bytes(`dm-outward-skey-v1|${familyId}|${scheduleId}`);
}

export function emergencyKeyAad(grantId: string, epoch: number): Uint8Array {
  return utf8Bytes(`dm-outward-ekey-v1|${grantId}|${epoch}`);
}

export async function wrapUnderFamilyKey(params: {
  dk: Uint8Array;
  slot: number;
  secret: Uint8Array;
  aad: Uint8Array;
  nonce?: Uint8Array;
}): Promise<Uint8Array> {
  if (params.slot !== SLOT_STANDARD && params.slot !== SLOT_PRIVATE) throw new OutwardSealError("bad slot");
  const subkey = await hkdfSha256(params.dk, null, concatBytes(utf8Bytes("dm-outward-wrap-v1|"), params.aad), KEY_LEN);
  try {
    const iv = params.nonce ?? randomBytes(NONCE_LEN);
    const ct = await aesGcmEncrypt(subkey, iv, params.secret, params.aad);
    return concatBytes(new Uint8Array([params.slot]), iv, ct);
  } finally {
    zeroizeBytes(subkey);
  }
}

export async function unwrapUnderFamilyKey(params: {
  dk: Uint8Array;
  value: Uint8Array;
  aad: Uint8Array;
}): Promise<{ slot: number; secret: Uint8Array }> {
  const v = params.value;
  if (v.length < 1 + NONCE_LEN + TAG_LEN || (v[0] !== SLOT_STANDARD && v[0] !== SLOT_PRIVATE)) {
    throw new OutwardSealError("bad wrapped value");
  }
  const subkey = await hkdfSha256(params.dk, null, concatBytes(utf8Bytes("dm-outward-wrap-v1|"), params.aad), KEY_LEN);
  try {
    const secret = await aesGcmDecrypt(subkey, v.subarray(1, 1 + NONCE_LEN), v.subarray(1 + NONCE_LEN), params.aad);
    return { slot: v[0], secret };
  } catch {
    throw new OutwardSealError("wrapped value does not open");
  } finally {
    zeroizeBytes(subkey);
  }
}

/** The slot byte of a stored sealed value, or null when it is malformed. */
export function wrappedValueSlot(value: Uint8Array | null | undefined): number | null {
  if (!value || value.length < 1 + NONCE_LEN + TAG_LEN) return null;
  return value[0] === SLOT_STANDARD || value[0] === SLOT_PRIVATE ? value[0] : null;
}

// --- emergency keys -----------------------------------------------------------

export async function emergencyKey(params: {
  shareA: Uint8Array;
  shareB: Uint8Array;
  familyId: string;
  grantId: string;
  epoch: number;
}): Promise<Uint8Array> {
  const ikm = concatBytes(params.shareA, params.shareB);
  try {
    return await hkdfSha256(
      ikm,
      null,
      utf8Bytes(`dm-bg-2of2|dm-bg-2of2-v4|${params.familyId}|${params.grantId}|${params.epoch}`),
      KEY_LEN,
    );
  } finally {
    zeroizeBytes(ikm);
  }
}

export const shareAAad = (grantId: string, epoch: number): Uint8Array =>
  utf8Bytes(`dm-bg-share-a-v4|${grantId}|${epoch}`);
export const shareBAad = (grantId: string, epoch: number): Uint8Array =>
  utf8Bytes(`dm-bg-share-b-v5|${grantId}|${epoch}`);
export const shareBReleaseAad = (grantId: string, requestId: string, epoch: number): Uint8Array =>
  utf8Bytes(`dm-bg-share-b-release-v1|${grantId}|${requestId}|${epoch}`);

export const contactHash = (ownerEmail: string): Promise<Uint8Array> => recoveryContactHash(ownerEmail);

const BREAKGLASS_V5_MAGIC = new Uint8Array([0x44, 0x4d, 0x42, 0x47, 0x05, 0x00]); // "DMBG" 05 00

function u32(n: number): Uint8Array {
  if (!Number.isInteger(n) || n < 0 || n > 0xffffffff) throw new OutwardSealError("u32 out of range");
  const b = new Uint8Array(4);
  new DataView(b.buffer).setUint32(0, n, false);
  return b;
}

export function shareBFrameV5(params: {
  grantId: string;
  ownerId: string;
  contact: Uint8Array;
  delaySeconds: number;
  epoch: number;
  shareB: Uint8Array;
}): Uint8Array {
  if (params.contact.length !== 32 || params.shareB.length !== 32) {
    throw new OutwardSealError("contact hash and share are 32 bytes");
  }
  return concatBytes(
    BREAKGLASS_V5_MAGIC,
    uuidBytes(params.grantId),
    uuidBytes(params.ownerId),
    params.contact,
    u32(params.delaySeconds),
    u32(params.epoch),
    params.shareB,
  );
}

/** One emergency key epoch, made on the owner's device. `kEmergency` stays on the
 *  device only long enough to seal the first snapshot; the caller wipes it. */
export async function buildEmergencyKeys(params: {
  familyId: string;
  grantId: string;
  ownerId: string;
  ownerEmail: string;
  delaySeconds: number;
  epoch: number;
  contactPubVault: Uint8Array;
  pubRecovery: Uint8Array;
  /** Seals `K_emergency` under DK_Standard (or DK_Private for a private grant). */
  wrapEmergencyKey: (kEmergency: Uint8Array, aad: Uint8Array) => Promise<Uint8Array>;
}): Promise<{
  epoch: number;
  wrappedShareA: Uint8Array;
  wrappedShareB: Uint8Array;
  wrappedEmergencyKey: Uint8Array;
  kEmergency: Uint8Array;
}> {
  const shareA = randomBytes(KEY_LEN);
  const shareB = randomBytes(KEY_LEN);
  let framedB: Uint8Array | null = null;
  try {
    const kEmergency = await emergencyKey({
      shareA,
      shareB,
      familyId: params.familyId,
      grantId: params.grantId,
      epoch: params.epoch,
    });
    const wrappedShareA = await wrapKeyToXwing(params.contactPubVault, shareA, shareAAad(params.grantId, params.epoch));
    framedB = shareBFrameV5({
      grantId: params.grantId,
      ownerId: params.ownerId,
      contact: await contactHash(params.ownerEmail),
      delaySeconds: params.delaySeconds,
      epoch: params.epoch,
      shareB,
    });
    const wrappedShareB = await wrapKeyToXwing(params.pubRecovery, framedB, shareBAad(params.grantId, params.epoch));
    const wrappedEmergencyKey = await params.wrapEmergencyKey(kEmergency, emergencyKeyAad(params.grantId, params.epoch));
    return { epoch: params.epoch, wrappedShareA, wrappedShareB, wrappedEmergencyKey, kEmergency };
  } finally {
    zeroizeBytes(shareA);
    zeroizeBytes(shareB);
    zeroizeBytes(framedB);
  }
}

/** The contact's side of a release: unwrap both shares with its own vault seed
 *  and derive `K_emergency`. The server never held both shares. */
export async function contactEmergencyKey(params: {
  ownerFamilyId: string;
  grantId: string;
  requestId: string;
  epoch: number;
  wrappedShareA: Uint8Array;
  wrappedShareBRelease: Uint8Array;
  unwrapToVault: (wrapped: Uint8Array, aad: Uint8Array) => Promise<Uint8Array>;
}): Promise<Uint8Array> {
  const shareA = await params.unwrapToVault(params.wrappedShareA, shareAAad(params.grantId, params.epoch));
  let shareB: Uint8Array | null = null;
  try {
    shareB = await params.unwrapToVault(
      params.wrappedShareBRelease,
      shareBReleaseAad(params.grantId, params.requestId, params.epoch),
    );
    if (shareA.length !== KEY_LEN || shareB.length !== KEY_LEN) throw new OutwardSealError("bad share");
    return await emergencyKey({
      shareA,
      shareB,
      familyId: params.ownerFamilyId,
      grantId: params.grantId,
      epoch: params.epoch,
    });
  } finally {
    zeroizeBytes(shareA);
    zeroizeBytes(shareB);
  }
}

/** X-Wing unwrap with a vault seed; exposed for the contact-side release. */
export const unwrapWithVaultSeed = (seed: Uint8Array, wrapped: Uint8Array, aad: Uint8Array): Promise<Uint8Array> =>
  unwrapKeyFromXwing(seed, wrapped, aad);

// --- links ----------------------------------------------------------------------------------

export function newLinkKey(): Uint8Array {
  return randomBytes(KEY_LEN);
}

export function newSalt(): Uint8Array {
  return randomBytes(SALT_LEN);
}

/** A capability token as the server writes it into a `#token=` fragment: percent-encoded
 *  with nothing left safe but `A-Z a-z 0-9 - _ . ~` (Python `quote(token, safe="")`), so
 *  `encodeURIComponent`'s extra `! ' ( ) *` are escaped too. Twin of Android/iOS
 *  `capabilityFragment`; pinned by the fixture's `url` block. */
export function capabilityFragmentToken(token: string): string {
  return encodeURIComponent(token).replace(/[!'()*]/g, (c) => `%${c.charCodeAt(0).toString(16).toUpperCase()}`);
}

/** `#token={token}&k={b64u(k_link)}` — the key is only ever in the fragment. */
export function linkFragment(token: string, kLink: Uint8Array): string {
  return `#token=${capabilityFragmentToken(token)}&k=${b64uEncode(kLink)}`;
}

/** The recipient URL on this origin's report (`/report`) or document (`/share`) landing. */
export function sealedLinkUrl(kind: "report" | "document", token: string, kLink: Uint8Array, origin?: string): string {
  return `${keylessLinkUrl(kind, token, origin)}&k=${b64uEncode(kLink)}`;
}

function keylessLinkUrl(kind: "report" | "document", token: string, origin?: string): string {
  const base = origin ?? (typeof window !== "undefined" ? window.location.origin : "");
  return `${base}${kind === "report" ? "/report" : "/share"}#token=${capabilityFragmentToken(token)}`;
}

/**
 * The recipient URL for a sealed link: ALWAYS built on this client's own web origin, never on
 * an origin the server chose (a server naming another host would otherwise receive the key from
 * whoever opens the link, and it already holds the ciphertext). The server's key-less `url` is
 * only a consistency check: on our origin it must equal our key-less page URL exactly, else this
 * throws; on any other origin (or unreadable) it is ignored.
 */
export function keyedLinkUrl(
  serverUrl: string | null | undefined,
  kind: "report" | "document",
  token: string,
  kLink: Uint8Array,
  origin?: string,
): string {
  if (!token) throw new OutwardSealError("link has no token");
  const ours = keylessLinkUrl(kind, token, origin);
  if (serverUrl) {
    let serverOrigin: string | null = null;
    try {
      serverOrigin = new URL(serverUrl).origin;
    } catch {
      serverOrigin = null;
    }
    if (serverOrigin !== null && serverOrigin === new URL(ours).origin && serverUrl !== ours) {
      throw new OutwardSealError("link url does not match this link");
    }
  }
  return `${ours}&k=${b64uEncode(kLink)}`;
}

/** A 32-byte key from the fragment's `k`, or null when it is missing or malformed. */
export function parseLinkKey(k: string | null | undefined): Uint8Array | null {
  if (!k) return null;
  try {
    const out = b64uDecode(k);
    return out.length === KEY_LEN ? out : null;
  } catch {
    return null;
  }
}

// --- emergency approval and safety code -------------------------------------

const SAFETY_CODE_GROUPS = 6;
const SAFETY_CODE_GROUP_BYTES = 5;

/**
 * A family's safety code: SHA-256 over `dm-vault-safety-v1|{family_id lowercase}|` followed by
 * the raw vault public key; the first 30 bytes read as six 5-byte big-endian integers, each mod
 * 100000, zero-padded to five digits and joined by single spaces (35 characters). Twin of Android
 * `OutwardSeal.safetyCode` ↔ iOS `OutwardSeal.safetyCode`; pinned by the fixture's `safety_code`.
 */
export async function safetyCode(familyId: string, pubVault: Uint8Array): Promise<string> {
  const digest = await sha256(concatBytes(utf8Bytes(`dm-vault-safety-v1|${familyId.toLowerCase()}|`), pubVault));
  const groups: string[] = [];
  for (let g = 0; g < SAFETY_CODE_GROUPS; g++) {
    let n = 0;
    for (let i = 0; i < SAFETY_CODE_GROUP_BYTES; i++) n = n * 256 + digest[g * SAFETY_CODE_GROUP_BYTES + i];
    groups.push(String(n % 100000).padStart(5, "0"));
  }
  return groups.join(" ");
}

/** What a person approved when they saved an emergency grant. The device seals it
 *  under the family key; the server stores it and cannot forge it. */
export interface EmergencyApproval {
  v: 1;
  /** 1 … 2^31-1; each human save writes one more than any it has seen. */
  seq: number;
  grant_id: string;
  connection_id: string;
  contact_family_id: string;
  /** Lowercase hex SHA-256 of the contact family's raw vault public key. */
  contact_key_sha256: string;
  member_id: string;
  delay_hours: number;
  include_private: boolean;
}

export const APPROVAL_SEQ_MAX = 2 ** 31 - 1;
const validSeq = (n: unknown): n is number =>
  typeof n === "number" && Number.isInteger(n) && n >= 1 && n <= APPROVAL_SEQ_MAX;

export const emergencyApprovalAad = (familyId: string, grantId: string): Uint8Array =>
  utf8Bytes(`dm-outward-eapproval-v1|${familyId.toLowerCase()}|${grantId.toLowerCase()}`);

/** The approval as sealed: compact JSON, these keys in this order, ids in lowercase (as the
 *  server writes a uuid). */
export function emergencyApprovalBytes(a: EmergencyApproval): Uint8Array {
  if (!validSeq(a.seq)) throw new OutwardSealError("approval seq out of range");
  const ordered: EmergencyApproval = {
    v: 1,
    seq: a.seq,
    grant_id: a.grant_id.toLowerCase(),
    connection_id: a.connection_id.toLowerCase(),
    contact_family_id: a.contact_family_id.toLowerCase(),
    contact_key_sha256: a.contact_key_sha256.toLowerCase(),
    member_id: a.member_id.toLowerCase(),
    delay_hours: a.delay_hours,
    include_private: a.include_private,
  };
  return utf8Bytes(JSON.stringify(ordered));
}

/** An opened approval's plaintext, or null when it is not a version-1 approval. */
export function parseEmergencyApproval(bytes: Uint8Array): EmergencyApproval | null {
  let raw: unknown;
  try {
    raw = JSON.parse(bytesToUtf8(bytes));
  } catch {
    return null;
  }
  if (!raw || typeof raw !== "object") return null;
  const r = raw as Record<string, unknown>;
  const str = (k: string) => typeof r[k] === "string";
  if (
    r.v !== 1 ||
    !validSeq(r.seq) ||
    !str("grant_id") ||
    !str("connection_id") ||
    !str("contact_family_id") ||
    !str("contact_key_sha256") ||
    !str("member_id") ||
    typeof r.delay_hours !== "number" ||
    !Number.isInteger(r.delay_hours) ||
    typeof r.include_private !== "boolean"
  ) {
    return null;
  }
  return r as unknown as EmergencyApproval;
}

/** Lowercase hex SHA-256 of a contact's raw vault public key (the approval's `contact_key_sha256`). */
export async function contactKeySha256(pubVault: Uint8Array): Promise<string> {
  return bytesToHex(await sha256(pubVault));
}

/** Seal an approval with the same client seal as `wrapped_emergency_key`: the standard
 *  key (slot 1), or the private key (slot 2) for a private grant. */
export function sealEmergencyApproval(params: {
  dk: Uint8Array;
  slot: number;
  familyId: string;
  approval: EmergencyApproval;
  nonce?: Uint8Array;
}): Promise<Uint8Array> {
  return wrapUnderFamilyKey({
    dk: params.dk,
    slot: params.slot,
    secret: emergencyApprovalBytes(params.approval),
    aad: emergencyApprovalAad(params.familyId, params.approval.grant_id),
    nonce: params.nonce,
  });
}

/** Open a stored approval for THIS grant; throws `OutwardSealError` when it does not open or is
 *  not a version-1 approval. */
export async function openEmergencyApproval(params: {
  dk: Uint8Array;
  familyId: string;
  grantId: string;
  value: Uint8Array;
}): Promise<EmergencyApproval> {
  const { secret } = await unwrapUnderFamilyKey({
    dk: params.dk,
    value: params.value,
    aad: emergencyApprovalAad(params.familyId, params.grantId),
  });
  const approval = parseEmergencyApproval(secret);
  zeroizeBytes(secret);
  if (!approval) throw new OutwardSealError("not an emergency approval");
  return approval;
}

/** Why emergency keys must not be made (`checkEmergencyApproval`). */
export type EmergencyApprovalMismatch =
  | "own_family"
  | "contact_family"
  | "missing"
  | "grant"
  | "connection"
  | "member"
  | "delay"
  | "include_private"
  | "contact_key"
  | "stale_seq"
  /** A snapshot prepare at a key epoch older than this device remembers (never from the check). */
  | "stale_epoch";

export type EmergencyApprovalCheck = { ok: true } | { ok: false; mismatch: EmergencyApprovalMismatch };

const sameUuid = (a: string | null | undefined, b: string | null | undefined): boolean =>
  !!a && !!b && a.toLowerCase() === b.toLowerCase();

/**
 * Checks before any emergency key is made. Twin: Android
 * `OutwardSeal.checkEmergencyApproval` ↔ iOS `OutwardSeal.checkEmergencyApproval`.
 *
 * - The contact key answer must name the connection's other family as this device knows it
 *   (`connectionFamilyId`), never this family.
 * - `approval` is the opened stored approval (automatic pass) or the one built from what the
 *   person submitted (human save); null when missing or it did not open.
 * - The grant's current id, connection, person, delay and private choice, and the contact key's
 *   family and SHA-256, must all equal the approval.
 * - The approval's `seq` must not be lower than `rememberedSeq`, the highest this device has
 *   sealed or accepted for the grant (0 when none): an older approval replayed is refused.
 */
export async function checkEmergencyApproval(params: {
  familyId: string;
  grant: { id: string; connection_id: string; member_id: string; delay_hours: number; include_private: boolean };
  connectionFamilyId: string | null | undefined;
  contact: { family_id: string | null | undefined; pub_vault: string };
  approval: EmergencyApproval | null;
  rememberedSeq: number;
}): Promise<EmergencyApprovalCheck> {
  const { familyId, grant, contact, approval } = params;
  const fail = (mismatch: EmergencyApprovalMismatch): EmergencyApprovalCheck => ({ ok: false, mismatch });
  if (sameUuid(contact.family_id, familyId) || sameUuid(params.connectionFamilyId, familyId)) return fail("own_family");
  if (!sameUuid(contact.family_id, params.connectionFamilyId)) return fail("contact_family");
  if (!approval) return fail("missing");
  if (!sameUuid(approval.grant_id, grant.id)) return fail("grant");
  if (!sameUuid(approval.connection_id, grant.connection_id)) return fail("connection");
  if (!sameUuid(approval.contact_family_id, contact.family_id)) return fail("contact_family");
  let pub: Uint8Array;
  try {
    pub = b64uDecode(contact.pub_vault);
  } catch {
    return fail("contact_key");
  }
  if (approval.contact_key_sha256.toLowerCase() !== (await contactKeySha256(pub))) return fail("contact_key");
  if (!sameUuid(approval.member_id, grant.member_id)) return fail("member");
  if (approval.delay_hours !== grant.delay_hours) return fail("delay");
  if (approval.include_private !== grant.include_private) return fail("include_private");
  if (approval.seq < params.rememberedSeq) return fail("stale_seq");
  return { ok: true };
}
