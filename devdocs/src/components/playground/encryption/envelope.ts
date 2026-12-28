/**
 * The encryption lab's crypto, in Web Crypto. It reproduces the server's field encryption byte
 * for byte: app/security/envelope.py FamilyCipher, envelope version 2.1 (0x21).
 *
 *     header = 0x21 || slot(1) || key epoch(2, big-endian)
 *     aad    = header || "|" || "<family-id>|<context>", context = "record:<record-id>|<column>"
 *              for a medical record's column (app/security/field_aad.py, ADR-0067)
 *     subkey = HKDF-SHA256(key, salt = none, info = "dossiermd/envelope/v2.1|" + aad, 32 bytes)
 *     blob   = header || nonce(12) || AES-256-GCM(subkey, plaintext, aad)
 *
 * A family has two keys. Slot 1 is the standard key, slot 2 the key for private items.
 *
 * tests/test_devdocs_playground_envelope.py checks vectors.json (made by buildVectors below)
 * against the real Python code, so a change on either side fails a test.
 */

export type Bytes = Uint8Array<ArrayBuffer>;

export const KEY_LEN = 32;
export const NONCE_LEN = 12;
export const TAG_LEN = 16;
export const ENVELOPE_VERSION = 0x21;
export const HEADER_LEN = 4;
export const HKDF_LABEL = "dossiermd/envelope/v2.1|";

export const SLOT_STANDARD = 1;
export const SLOT_PRIVATE = 2;
export type Slot = typeof SLOT_STANDARD | typeof SLOT_PRIVATE;

/** What a member's device holds and sends with a request that needs it. */
export type FamilyKeys = { standard: Bytes; private: Bytes; epoch: number };

const encoder = new TextEncoder();

function subtle(): SubtleCrypto {
  const s = globalThis.crypto?.subtle;
  if (!s) throw new Error("Web Crypto is not available here. It needs a secure (https) page.");
  return s;
}

export function hasWebCrypto(): boolean {
  return Boolean(globalThis.crypto?.subtle);
}

// --- Byte helpers -------------------------------------------------------------------------

export function bytes(n: number): Bytes {
  return new Uint8Array(n);
}

export function randomBytes(n: number): Bytes {
  const out = bytes(n);
  globalThis.crypto.getRandomValues(out);
  return out;
}

export function concat(...parts: Bytes[]): Bytes {
  const out = bytes(parts.reduce((n, p) => n + p.length, 0));
  let at = 0;
  for (const p of parts) {
    out.set(p, at);
    at += p.length;
  }
  return out;
}

export function utf8(text: string): Bytes {
  return encoder.encode(text);
}

export function toHex(b: Uint8Array): string {
  return Array.from(b, (x) => x.toString(16).padStart(2, "0")).join("");
}

export function fromHex(hex: string): Bytes {
  const clean = hex.replace(/\s+/g, "");
  if (clean.length % 2 || /[^0-9a-f]/i.test(clean)) throw new Error("not a hex string");
  const out = bytes(clean.length / 2);
  for (let i = 0; i < out.length; i++) out[i] = parseInt(clean.slice(i * 2, i * 2 + 2), 16);
  return out;
}

export function equalBytes(a: Uint8Array, b: Uint8Array): boolean {
  return a.length === b.length && a.every((x, i) => x === b[i]);
}

/** A copy of `blob` with byte `index` XORed with `mask`. */
export function flipByte(blob: Bytes, index: number, mask: number): Bytes {
  const out = blob.slice();
  out[index] ^= mask & 0xff;
  return out;
}

// --- The context strings ------------------------------------------------------------------

/** The two encrypted columns the lab's record has, as the server names them. */
export const TITLE_COLUMN = "title_ciphertext";
export const BODY_COLUMN = "body_ciphertext";

/** app/models/record.py MedicalRecord.aad_context (app/security/field_aad.py field_aad). */
export function recordContext(recordId: string, column: string): string {
  return `record:${recordId}|${column}`;
}

/** app/security/envelope.py FamilyCipher._aad. FamilyCipher.family_id is str(uuid). */
export function fieldAad(familyId: string, context: string): string {
  return `${familyId}|${context}`;
}

/** The four bytes in front of every blob: version, slot, key epoch. */
export function envelopeHeader(slot: number, epoch: number): Bytes {
  return Uint8Array.of(ENVELOPE_VERSION, slot, epoch >> 8, epoch & 0xff) as Bytes;
}

/** The associated data of one blob: its own header, then the family and the context. */
export function blobAad(header: Bytes, familyId: string, context: string): Bytes {
  return concat(header, utf8(`|${fieldAad(familyId, context)}`));
}

// --- Primitives ---------------------------------------------------------------------------

/** AES-256-GCM encrypt. Returns ciphertext || tag(16), as Python's AESGCM.encrypt does. */
export async function gcmEncrypt(key: Bytes, nonce: Bytes, plaintext: Bytes, aad: Bytes): Promise<Bytes> {
  const k = await subtle().importKey("raw", key, "AES-GCM", false, ["encrypt"]);
  const out = await subtle().encrypt({ name: "AES-GCM", iv: nonce, additionalData: aad, tagLength: 128 }, k, plaintext);
  return new Uint8Array(out);
}

/** AES-256-GCM decrypt, or null when authentication fails (Python raises InvalidTag). */
export async function gcmDecrypt(key: Bytes, nonce: Bytes, data: Bytes, aad: Bytes): Promise<Bytes | null> {
  if (nonce.length !== NONCE_LEN || data.length < TAG_LEN) return null;
  const k = await subtle().importKey("raw", key, "AES-GCM", false, ["decrypt"]);
  try {
    const out = await subtle().decrypt({ name: "AES-GCM", iv: nonce, additionalData: aad, tagLength: 128 }, k, data);
    return new Uint8Array(out);
  } catch {
    return null;
  }
}

/**
 * The subkey of one blob: HKDF-SHA256 with no salt. Python's HKDF(salt=None) uses a salt of
 * 32 zero bytes; an empty HMAC key is zero-padded to the same block, so an empty salt here
 * gives the same output.
 */
export async function deriveSubkey(key: Bytes, aad: Bytes): Promise<Bytes> {
  const base = await subtle().importKey("raw", key, "HKDF", false, ["deriveBits"]);
  const info = concat(utf8(HKDF_LABEL), aad);
  const bits = await subtle().deriveBits({ name: "HKDF", hash: "SHA-256", salt: bytes(0), info }, base, KEY_LEN * 8);
  return new Uint8Array(bits);
}

// --- Field encryption (FamilyCipher) ------------------------------------------------------

function slotKey(keys: FamilyKeys, slot: Slot): Bytes {
  return slot === SLOT_PRIVATE ? keys.private : keys.standard;
}

/** FamilyCipher.encrypt_str: envelope version 2.1 under the blob's own subkey. */
export async function encryptField(
  keys: FamilyKeys,
  plaintext: string,
  familyId: string,
  context: string,
  { slot = SLOT_STANDARD, nonce = randomBytes(NONCE_LEN) }: { slot?: Slot; nonce?: Bytes } = {},
): Promise<Bytes> {
  const header = envelopeHeader(slot, keys.epoch);
  const aad = blobAad(header, familyId, context);
  const subkey = await deriveSubkey(slotKey(keys, slot), aad);
  return concat(header, nonce, await gcmEncrypt(subkey, nonce, utf8(plaintext), aad));
}

/** How a read ended before or at the tag check, as FamilyCipher.decrypt decides it. */
export type ReadStep = "opened" | "tag-failed" | "epoch-locked" | "not-readable";

export type DecryptResult = { ok: true; plaintext: string; step: "opened"; slot: Slot } | { ok: false; step: Exclude<ReadStep, "opened">; slot?: Slot };

const fatalUtf8 = new TextDecoder("utf-8", { fatal: true });

/**
 * FamilyCipher.decrypt_str for a blob of the family's own rows. The first four bytes choose the
 * key and are part of the subkey and of the associated data. A blob whose first bytes are not a
 * version 2.1 header is refused: the server knows three more framings, for shared copies, for
 * rows written without a key and for older data, and none of them opens a blob made as 2.1.
 */
export async function decryptField(keys: FamilyKeys, blob: Bytes, familyId: string, context: string): Promise<DecryptResult> {
  const slot = blob[1];
  if (blob.length < HEADER_LEN + NONCE_LEN + TAG_LEN || blob[0] !== ENVELOPE_VERSION || (slot !== SLOT_STANDARD && slot !== SLOT_PRIVATE)) {
    return { ok: false, step: "not-readable" };
  }
  if (slot === SLOT_PRIVATE && ((blob[2] << 8) | blob[3]) !== keys.epoch) return { ok: false, step: "epoch-locked", slot };
  const aad = blobAad(blob.slice(0, HEADER_LEN), familyId, context);
  const subkey = await deriveSubkey(slotKey(keys, slot), aad);
  const plain = await gcmDecrypt(subkey, blob.slice(HEADER_LEN, HEADER_LEN + NONCE_LEN), blob.slice(HEADER_LEN + NONCE_LEN), aad);
  return plain ? { ok: true, plaintext: fatalUtf8.decode(plain), step: "opened", slot } : { ok: false, step: "tag-failed", slot };
}

/** What a change of the family's keys does to one field: decrypt with the old, encrypt with the new. */
export async function reencryptField(oldKeys: FamilyKeys, newKeys: FamilyKeys, blob: Bytes, familyId: string, context: string, nonce?: Bytes): Promise<Bytes> {
  const read = await decryptField(oldKeys, blob, familyId, context);
  if (!read.ok) throw new Error("the field does not decrypt under the old key");
  return encryptField(newKeys, read.plaintext, familyId, context, { slot: read.slot, nonce });
}

// --- Labelled parts, for showing what is stored -------------------------------------------

export type PartName = "version" | "slot" | "epoch" | "nonce" | "ciphertext" | "tag" | "key";
export type Part = { name: PartName; start: number; bytes: Uint8Array };

function cut(blob: Uint8Array, layout: [PartName, number][]): Part[] {
  const parts: Part[] = [];
  let at = 0;
  for (const [name, len] of layout) {
    const take = Math.max(0, Math.min(len, blob.length - at));
    parts.push({ name, start: at, bytes: blob.subarray(at, at + take) });
    at += take;
  }
  return parts;
}

/** A field blob: version(1) || slot(1) || key epoch(2) || nonce(12) || ciphertext || tag(16). */
export function fieldParts(blob: Uint8Array): Part[] {
  return cut(blob, [
    ["version", 1],
    ["slot", 1],
    ["epoch", 2],
    ["nonce", NONCE_LEN],
    ["ciphertext", Math.max(0, blob.length - HEADER_LEN - NONCE_LEN - TAG_LEN)],
    ["tag", TAG_LEN],
  ]);
}

export function keyParts(key: Uint8Array): Part[] {
  return [{ name: "key", start: 0, bytes: key }];
}

/** Which part of a field blob a byte index falls in. */
export function partAt(blob: Uint8Array, index: number): PartName | null {
  const p = fieldParts(blob).find((part) => index >= part.start && index < part.start + part.bytes.length);
  return p ? p.name : null;
}

// --- A check the reader can run with the server's own code --------------------------------

export function pythonCheck(v: { keys: FamilyKeys; familyId: string; recordId: string; blob: Uint8Array }): string {
  return [
    "# Run from the repository root, with the backend's dependencies installed.",
    "# It builds a FamilyCipher directly, outside the audited boundary, only to check the bytes.",
    "from app.security.envelope import FamilyCipher",
    "",
    `family_id = "${v.familyId}"`,
    `standard_key = bytes.fromhex("${toHex(v.keys.standard)}")`,
    `private_key = bytes.fromhex("${toHex(v.keys.private)}")`,
    `record_id = "${v.recordId}"`,
    `blob = bytes.fromhex("${toHex(v.blob)}")`,
    "",
    "cipher = FamilyCipher(",
    "    family_id=family_id,",
    "    _dek=bytearray(standard_key),",
    "    _dk_private=bytearray(private_key),",
    `    key_epoch=${v.keys.epoch},`,
    "    strict_versioned=True,",
    ")",
    'print(cipher.decrypt_str(blob, context=f"record:{record_id}|title_ciphertext".encode()))',
    "",
  ].join("\n");
}

// --- Fixed vectors for the cross-check with the Python code -------------------------------

function pattern(start: number, n: number): Bytes {
  return Uint8Array.from({ length: n }, (_, i) => (start + i) & 0xff) as Bytes;
}

export const VECTOR_INPUTS = {
  keysA: { standard: pattern(0x40, 32), private: pattern(0x00, 32), epoch: 1 },
  keysB: { standard: pattern(0x60, 32), private: pattern(0x80, 32), epoch: 1 },
  newKeysA: { standard: pattern(0xa0, 32), private: pattern(0xc8, 32), epoch: 2 },
  familyA: "6f1c2b9e-4d3a-4e8f-9b21-7a5c3d2e1f00",
  familyB: "0a9b8c7d-6e5f-4a3b-8c2d-1e0f9a8b7c6d",
  record1: "3e2d1c0b-9a8f-4e6d-8c4b-3a2918a7b6c5",
  record2: "c5b6a7d8-e9f0-4a1b-9c2d-3e4f5a6b7c8d",
  title: "Type 2 diabetes",
  body: "Diagnosed 2019. Metformin 500 mg twice a day.",
  nonces: {
    title: pattern(0x30, 12),
    body: pattern(0x50, 12),
    privateTitle: pattern(0x10, 12),
    changedTitle: pattern(0xc0, 12),
  },
} as const;

function keysHex(k: FamilyKeys) {
  return { standard: toHex(k.standard), private: toHex(k.private), epoch: k.epoch };
}

/** The vectors in vectors.json, built from VECTOR_INPUTS with the functions above. */
export async function buildVectors() {
  const v = VECTOR_INPUTS;
  const titleContext = recordContext(v.record1, TITLE_COLUMN);
  const title = await encryptField(v.keysA, v.title, v.familyA, titleContext, { nonce: v.nonces.title });
  const body = await encryptField(v.keysA, v.body, v.familyA, recordContext(v.record1, BODY_COLUMN), { nonce: v.nonces.body });
  const privateTitle = await encryptField(v.keysA, v.title, v.familyA, titleContext, { slot: SLOT_PRIVATE, nonce: v.nonces.privateTitle });
  return {
    note: "Generated by envelope.ts buildVectors(). Run UPDATE_VECTORS=1 npx vitest run src/components/playground/encryption to rewrite.",
    inputs: {
      keys_a: keysHex(v.keysA),
      keys_b: keysHex(v.keysB),
      new_keys_a: keysHex(v.newKeysA),
      family_a: v.familyA,
      family_b: v.familyB,
      record_1: v.record1,
      record_2: v.record2,
      title: v.title,
      body: v.body,
    },
    title_blob: toHex(title),
    body_blob: toHex(body),
    private_title_blob: toHex(privateTitle),
    flipped_title_blob: toHex(flipByte(title, HEADER_LEN + NONCE_LEN, 0x01)),
    relabelled_slot_blob: toHex(flipByte(title, 1, SLOT_STANDARD ^ SLOT_PRIVATE)),
    relabelled_epoch_blob: toHex(flipByte(title, 3, 0x03)),
    version_1_title_blob: toHex(flipByte(title, 0, ENVELOPE_VERSION ^ 0x01)),
    version_2_title_blob: toHex(flipByte(title, 0, ENVELOPE_VERSION ^ 0x02)),
    changed_title_blob: toHex(await reencryptField(v.keysA, v.newKeysA, title, v.familyA, titleContext, v.nonces.changedTitle)),
    nonces: Object.fromEntries(Object.entries(v.nonces).map(([k, n]) => [k, toHex(n)])),
    python_check: pythonCheck({ keys: v.keysA, familyId: v.familyA, recordId: v.record1, blob: title }),
  };
}
