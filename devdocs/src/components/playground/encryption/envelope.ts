/**
 * The encryption lab's crypto, in Web Crypto. It reproduces the server's formats byte for byte:
 *
 * - key wrap: app/security/kms.py LocalKMS (and the kms/ sidecar, same format):
 *     nonce(12) || AES-256-GCM(dek, aad = "family:<family-id>")   (ciphertext then 16-byte tag)
 * - field encryption: app/security/envelope.py FamilyCipher, envelope version 2:
 *     aad    = "<family-id>|<context>", context = "record:<record-id>|<column>" for a medical
 *              record's column (app/security/field_aad.py, ADR-0067)
 *     subkey = HKDF-SHA256(dek, salt = none, info = "dossiermd/envelope/v2|" + aad, 32 bytes)
 *     blob   = 0x02 || nonce(12) || AES-256-GCM(subkey, plaintext, aad)
 * - decryption follows FamilyCipher.decrypt's order: a known version byte (1 or 2) is tried
 *   first, then the legacy unversioned framing under the DEK.
 *
 * tests/test_devdocs_playground_envelope.py checks vectors.json (made by buildVectors below)
 * against the real Python code, so a change on either side fails a test.
 */

export type Bytes = Uint8Array<ArrayBuffer>;

export const KEY_LEN = 32;
export const NONCE_LEN = 12;
export const TAG_LEN = 16;
export const ENVELOPE_VERSION = 2;
export const KNOWN_VERSIONS = [1, 2] as const;
export const HKDF_LABEL = "dossiermd/envelope/v2|";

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

/** app/security/boundary.py _aad: the AAD a wrapped DEK is bound to. */
export function wrapAad(familyId: string): string {
  return `family:${familyId}`;
}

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

/** The HKDF info of FamilyCipher._subkey. */
export function hkdfInfo(aad: string): string {
  return HKDF_LABEL + aad;
}

// --- Primitives ---------------------------------------------------------------------------

/** AES-256-GCM encrypt. Returns ciphertext || tag(16), as Python's AESGCM.encrypt does. */
export async function gcmEncrypt(key: Bytes, nonce: Bytes, plaintext: Bytes, aad: string): Promise<Bytes> {
  const k = await subtle().importKey("raw", key, "AES-GCM", false, ["encrypt"]);
  const out = await subtle().encrypt({ name: "AES-GCM", iv: nonce, additionalData: utf8(aad), tagLength: 128 }, k, plaintext);
  return new Uint8Array(out);
}

/** AES-256-GCM decrypt, or null when authentication fails (Python raises InvalidTag). */
export async function gcmDecrypt(key: Bytes, nonce: Bytes, data: Bytes, aad: string): Promise<Bytes | null> {
  if (nonce.length !== NONCE_LEN || data.length < TAG_LEN) return null;
  const k = await subtle().importKey("raw", key, "AES-GCM", false, ["decrypt"]);
  try {
    const out = await subtle().decrypt({ name: "AES-GCM", iv: nonce, additionalData: utf8(aad), tagLength: 128 }, k, data);
    return new Uint8Array(out);
  } catch {
    return null;
  }
}

/**
 * FamilyCipher._subkey: HKDF-SHA256 with no salt. Python's HKDF(salt=None) uses a salt of
 * 32 zero bytes; an empty HMAC key is zero-padded to the same block, so an empty salt here
 * gives the same output.
 */
export async function deriveSubkey(dek: Bytes, aad: string): Promise<Bytes> {
  const base = await subtle().importKey("raw", dek, "HKDF", false, ["deriveBits"]);
  const bits = await subtle().deriveBits({ name: "HKDF", hash: "SHA-256", salt: bytes(0), info: utf8(hkdfInfo(aad)) }, base, KEY_LEN * 8);
  return new Uint8Array(bits);
}

// --- Key wrapping (the KMS) ---------------------------------------------------------------

/** LocalKMS.wrap: nonce(12) || AES-256-GCM(masterKey, dek, "family:<id>"). */
export async function kmsWrap(masterKey: Bytes, dek: Bytes, familyId: string, nonce: Bytes = randomBytes(NONCE_LEN)): Promise<Bytes> {
  return concat(nonce, await gcmEncrypt(masterKey, nonce, dek, wrapAad(familyId)));
}

/** LocalKMS.unwrap, or null when the wrap does not authenticate. */
export async function kmsUnwrap(masterKey: Bytes, wrapped: Bytes, familyId: string): Promise<Bytes | null> {
  return gcmDecrypt(masterKey, wrapped.subarray(0, NONCE_LEN), wrapped.subarray(NONCE_LEN), wrapAad(familyId));
}

// --- Field encryption (FamilyCipher) ------------------------------------------------------

/** FamilyCipher.encrypt_str: envelope version 2 under the per-record subkey. */
export async function encryptField(dek: Bytes, plaintext: string, familyId: string, context: string, nonce: Bytes = randomBytes(NONCE_LEN)): Promise<Bytes> {
  const aad = fieldAad(familyId, context);
  const subkey = await deriveSubkey(dek, aad);
  return concat(Uint8Array.of(ENVELOPE_VERSION) as Bytes, nonce, await gcmEncrypt(subkey, nonce, utf8(plaintext), aad));
}

export type Framing = "v2" | "v1" | "legacy";

/** One decryption attempt, in the order FamilyCipher.decrypt makes them. */
export type Attempt = { framing: Framing; key: "subkey" | "dek"; ok: boolean };

export type DecryptResult =
  | { ok: true; plaintext: string; attempts: Attempt[] }
  | { ok: false; attempts: Attempt[] };

const fatalUtf8 = new TextDecoder("utf-8", { fatal: true });

/**
 * FamilyCipher.decrypt_str, step by step. A leading 1 or 2 is read as a version byte and
 * tried with that version's key (2: the HKDF subkey; 1: the DEK). If that fails, or the first
 * byte is not a known version, the whole blob is read as the legacy nonce || ciphertext
 * under the DEK. If that fails too, the server raises InvalidTag.
 */
export async function decryptField(dek: Bytes, blob: Bytes, familyId: string, context: string): Promise<DecryptResult> {
  const aad = fieldAad(familyId, context);
  const attempts: Attempt[] = [];
  const finish = (plain: Bytes): DecryptResult => ({ ok: true, plaintext: fatalUtf8.decode(plain), attempts });
  const first = blob[0];
  if (blob.length > 0 && (first === 1 || first === 2)) {
    const key = first === 2 ? await deriveSubkey(dek, aad) : dek;
    const plain = await gcmDecrypt(key, blob.subarray(1, 1 + NONCE_LEN), blob.subarray(1 + NONCE_LEN), aad);
    attempts.push({ framing: first === 2 ? "v2" : "v1", key: first === 2 ? "subkey" : "dek", ok: plain !== null });
    if (plain) return finish(plain);
  }
  const plain = await gcmDecrypt(dek, blob.subarray(0, NONCE_LEN), blob.subarray(NONCE_LEN), aad);
  attempts.push({ framing: "legacy", key: "dek", ok: plain !== null });
  return plain ? finish(plain) : { ok: false, attempts };
}

/** What DEK rotation does to one field: decrypt under the old DEK, encrypt under the new. */
export async function reencryptField(oldDek: Bytes, newDek: Bytes, blob: Bytes, familyId: string, context: string, nonce?: Bytes): Promise<Bytes> {
  const read = await decryptField(oldDek, blob, familyId, context);
  if (!read.ok) throw new Error("the field does not decrypt under the old key");
  return encryptField(newDek, read.plaintext, familyId, context, nonce);
}

// --- Labelled parts, for showing what is stored -------------------------------------------

export type PartName = "version" | "nonce" | "ciphertext" | "tag" | "key";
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

/** A field blob: version(1) || nonce(12) || ciphertext || tag(16). */
export function fieldParts(blob: Uint8Array): Part[] {
  return cut(blob, [
    ["version", 1],
    ["nonce", NONCE_LEN],
    ["ciphertext", Math.max(0, blob.length - 1 - NONCE_LEN - TAG_LEN)],
    ["tag", TAG_LEN],
  ]);
}

/** A wrapped DEK: nonce(12) || ciphertext(32) || tag(16). No version byte. */
export function wrapParts(wrapped: Uint8Array): Part[] {
  return cut(wrapped, [
    ["nonce", NONCE_LEN],
    ["ciphertext", Math.max(0, wrapped.length - NONCE_LEN - TAG_LEN)],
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

export function pythonCheck(v: { masterKey: Uint8Array; familyId: string; wrappedDek: Uint8Array; recordId: string; blob: Uint8Array }): string {
  return [
    "# Run from the repository root, with the backend's dependencies installed.",
    "# It builds a FamilyCipher directly, outside the audited boundary, only to check the bytes.",
    "from app.security.envelope import FamilyCipher",
    "from app.security.kms import LocalKMS",
    "",
    `master_key = bytes.fromhex("${toHex(v.masterKey)}")`,
    `family_id = "${v.familyId}"`,
    `wrapped_dek = bytes.fromhex("${toHex(v.wrappedDek)}")`,
    `record_id = "${v.recordId}"`,
    `blob = bytes.fromhex("${toHex(v.blob)}")`,
    "",
    'dek = LocalKMS(master_key).unwrap(wrapped_dek, aad=f"family:{family_id}".encode())',
    "cipher = FamilyCipher(family_id=family_id, _dek=bytearray(dek))",
    'print(cipher.decrypt_str(blob, context=f"record:{record_id}|title_ciphertext".encode()))',
    "",
  ].join("\n");
}

// --- Fixed vectors for the cross-check with the Python code -------------------------------

function pattern(start: number, n: number): Bytes {
  return Uint8Array.from({ length: n }, (_, i) => (start + i) & 0xff) as Bytes;
}

export const VECTOR_INPUTS = {
  masterKey: pattern(0x00, 32),
  newMasterKey: pattern(0x80, 32),
  dekA: pattern(0x40, 32),
  dekB: pattern(0x60, 32),
  newDekA: pattern(0xa0, 32),
  familyA: "6f1c2b9e-4d3a-4e8f-9b21-7a5c3d2e1f00",
  familyB: "0a9b8c7d-6e5f-4a3b-8c2d-1e0f9a8b7c6d",
  record1: "3e2d1c0b-9a8f-4e6d-8c4b-3a2918a7b6c5",
  record2: "c5b6a7d8-e9f0-4a1b-9c2d-3e4f5a6b7c8d",
  title: "Type 2 diabetes",
  body: "Diagnosed 2019. Metformin 500 mg twice a day.",
  nonces: {
    wrapA: pattern(0x10, 12),
    wrapB: pattern(0x20, 12),
    title: pattern(0x30, 12),
    body: pattern(0x50, 12),
    rewrapA: pattern(0x70, 12),
    rewrapB: pattern(0x90, 12),
    rotWrapA: pattern(0xb0, 12),
    rotTitle: pattern(0xc0, 12),
  },
} as const;

/** The vectors in vectors.json, built from VECTOR_INPUTS with the functions above. */
export async function buildVectors() {
  const v = VECTOR_INPUTS;
  const ctx1 = recordContext(v.record1, TITLE_COLUMN);
  const ctx1Body = recordContext(v.record1, BODY_COLUMN);
  const wrappedA = await kmsWrap(v.masterKey, v.dekA, v.familyA, v.nonces.wrapA);
  const wrappedB = await kmsWrap(v.masterKey, v.dekB, v.familyB, v.nonces.wrapB);
  const title = await encryptField(v.dekA, v.title, v.familyA, ctx1, v.nonces.title);
  const body = await encryptField(v.dekA, v.body, v.familyA, ctx1Body, v.nonces.body);
  const rotatedTitle = await reencryptField(v.dekA, v.newDekA, title, v.familyA, ctx1, v.nonces.rotTitle);
  return {
    note: "Generated by envelope.ts buildVectors(). Run UPDATE_VECTORS=1 npx vitest run src/components/playground/encryption to rewrite.",
    inputs: {
      master_key: toHex(v.masterKey),
      new_master_key: toHex(v.newMasterKey),
      dek_a: toHex(v.dekA),
      dek_b: toHex(v.dekB),
      new_dek_a: toHex(v.newDekA),
      family_a: v.familyA,
      family_b: v.familyB,
      record_1: v.record1,
      record_2: v.record2,
      title: v.title,
      body: v.body,
    },
    wrapped_dek_a: toHex(wrappedA),
    wrapped_dek_b: toHex(wrappedB),
    subkey_a_record_1: toHex(await deriveSubkey(v.dekA, fieldAad(v.familyA, ctx1))),
    title_blob: toHex(title),
    body_blob: toHex(body),
    flipped_title_blob: toHex(flipByte(title, 1 + NONCE_LEN, 0x01)),
    version_1_title_blob: toHex(flipByte(title, 0, 0x03)),
    rewrapped_dek_a: toHex(await kmsWrap(v.newMasterKey, v.dekA, v.familyA, v.nonces.rewrapA)),
    rewrapped_dek_b: toHex(await kmsWrap(v.newMasterKey, v.dekB, v.familyB, v.nonces.rewrapB)),
    rotated_wrapped_dek_a: toHex(await kmsWrap(v.masterKey, v.newDekA, v.familyA, v.nonces.rotWrapA)),
    rotated_title_blob: toHex(rotatedTitle),
    nonces: Object.fromEntries(Object.entries(v.nonces).map(([k, n]) => [k, toHex(n)])),
    python_check: pythonCheck({ masterKey: v.masterKey, familyId: v.familyA, wrappedDek: wrappedA, recordId: v.record1, blob: title }),
  };
}
