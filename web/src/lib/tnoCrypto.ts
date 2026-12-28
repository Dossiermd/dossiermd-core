/**
 * TNO Zero-Standing-Key client cryptography (`X-Wing`, RFC 9807 `OPAQUE-P256-SHA256`, `X-Vault-Grant`).
 *
 * Twin implementations (pinned byte-for-byte on `tests/fixtures/tno_crypto_vectors_v1.json`):
 * - Backend Python: `app/security/{xwing,opaque,vault_grant,envelope,boundary}.py`
 * - Android Kotlin: `android/app/src/main/java/com/dossiermd/security/TnoCrypto.kt`
 * - iOS Swift: `ios/DossierMD/Security/TnoCrypto.swift`
 *
 * Backed by audited pure-JS `@noble/*` primitives (`@noble/post-quantum`, `@noble/curves`,
 * `@noble/hashes`) plus WebCrypto AES-256-GCM (zero WASM, keeps CSP intact without `wasm-unsafe-eval`).
 */

import { ed25519, x25519 } from "@noble/curves/ed25519.js";
import { p256, p256_hasher, p256_oprf } from "@noble/curves/nist.js";
import { argon2idAsync } from "@noble/hashes/argon2.js";
import {
  expand as hkdfExpand,
  extract as hkdfExtract,
  hkdf as nobleHkdf,
} from "@noble/hashes/hkdf.js";
import { hmac as nobleHmac } from "@noble/hashes/hmac.js";
import { sha256 as nobleSha256 } from "@noble/hashes/sha2.js";
import {
  sha3_256 as nobleSha3_256,
  sha3_512 as nobleSha3_512,
  shake128 as nobleShake128,
  shake256 as nobleShake256,
} from "@noble/hashes/sha3.js";
import { ml_kem768 } from "@noble/post-quantum/ml-kem.js";

// --- Byte & Base64url helpers ------------------------------------------------
const ENC = new TextEncoder();
const DEC = new TextDecoder();

export function utf8Bytes(s: string): Uint8Array {
  return ENC.encode(s);
}

export function bytesToUtf8(b: Uint8Array): string {
  return DEC.decode(b);
}

export function concatBytes(...parts: Uint8Array[]): Uint8Array {
  let total = 0;
  for (const p of parts) total += p.length;
  const out = new Uint8Array(total);
  let offset = 0;
  for (const p of parts) {
    out.set(p, offset);
    offset += p.length;
  }
  return out;
}

export function bytesToHex(b: Uint8Array): string {
  let out = "";
  for (let i = 0; i < b.length; i++) out += b[i].toString(16).padStart(2, "0");
  return out;
}

export function hexToBytes(hex: string): Uint8Array {
  const clean = hex.trim();
  if (clean.length % 2 !== 0) throw new Error("invalid hex length");
  const out = new Uint8Array(clean.length / 2);
  for (let i = 0; i < out.length; i++) {
    out[i] = parseInt(clean.slice(2 * i, 2 * i + 2), 16);
  }
  return out;
}

export function b64uEncode(bytes: Uint8Array): string {
  let bin = "";
  for (let i = 0; i < bytes.length; i++) bin += String.fromCharCode(bytes[i]);
  return btoa(bin).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/g, "");
}

export function b64uDecode(text: string): Uint8Array {
  const std = text.trim().replace(/=+$/g, "").replace(/-/g, "+").replace(/_/g, "/");
  if (std.length % 4 === 1) throw new Error("invalid base64url length");
  const pad = std + "=".repeat((4 - (std.length % 4)) % 4);
  const bin = atob(pad);
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
  return out;
}

export function constantTimeEqual(a: Uint8Array, b: Uint8Array): boolean {
  if (a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i++) diff |= a[i] ^ b[i];
  return diff === 0;
}

export function zeroizeBytes(buf: Uint8Array | null | undefined): void {
  if (buf) buf.fill(0);
}

function u16be(n: number): Uint8Array {
  return new Uint8Array([(n >>> 8) & 0xff, n & 0xff]);
}

function u32be(n: number): Uint8Array {
  return new Uint8Array([(n >>> 24) & 0xff, (n >>> 16) & 0xff, (n >>> 8) & 0xff, n & 0xff]);
}

function u64be(n: number | bigint): Uint8Array {
  const out = new Uint8Array(8);
  new DataView(out.buffer).setBigUint64(0, BigInt(n), false);
  return out;
}

function toArrayBuffer(u8: Uint8Array): ArrayBuffer {
  const copy = new Uint8Array(u8.byteLength);
  copy.set(u8);
  return copy.buffer;
}

// --- FIPS 202 SHA3 / SHAKE, SHA-256, X25519 & Ed25519 (@noble/*) -------------
export const sha3_256 = (msg: Uint8Array): Uint8Array => nobleSha3_256(msg);
export const sha3_512 = (msg: Uint8Array): Uint8Array => nobleSha3_512(msg);
export const shake128 = (msg: Uint8Array, outLen: number): Uint8Array =>
  nobleShake128(msg, { dkLen: outLen });
export const shake256 = (msg: Uint8Array, outLen: number): Uint8Array =>
  nobleShake256(msg, { dkLen: outLen });

export async function sha256(data: Uint8Array): Promise<Uint8Array> {
  return new Uint8Array(await crypto.subtle.digest("SHA-256", toArrayBuffer(data)));
}

export function x25519ScalarMult(scalarBytes: Uint8Array, uBytes: Uint8Array): Uint8Array {
  return x25519.scalarMult(scalarBytes, uBytes);
}

export function x25519PublicFromPrivate(sk: Uint8Array): Uint8Array {
  return x25519.getPublicKey(sk);
}

export async function ed25519PublicKeyFromSeed(seed32: Uint8Array): Promise<Uint8Array> {
  return ed25519.getPublicKey(seed32);
}

export async function ed25519Sign(seed32: Uint8Array, msg: Uint8Array): Promise<Uint8Array> {
  return ed25519.sign(msg, seed32);
}

export async function ed25519Verify(
  pub32: Uint8Array,
  msg: Uint8Array,
  sig64: Uint8Array,
): Promise<boolean> {
  if (pub32.length !== 32 || sig64.length !== 64) return false;
  try {
    return ed25519.verify(sig64, msg, pub32);
  } catch {
    return false;
  }
}

// --- FIPS 203 ML-KEM-768 + IETF X-Wing (@noble/post-quantum) -----------------
export const MLKEM768_PK_LEN = 1184;
export const MLKEM768_SK_LEN = 2400;
export const MLKEM768_CT_LEN = 1088;
export const XWING_PK_LEN = 1216;
export const XWING_CT_LEN = 1120;
const XWING_LABEL = utf8Bytes("\\.//^\\");

export interface XWingKeyPair {
  publicKey: Uint8Array;
  seed: Uint8Array;
  dkM: Uint8Array;
  skX: Uint8Array;
}

export function xwingKeygenDerand(seed: Uint8Array): XWingKeyPair {
  if (seed.length !== 32) throw new Error("X-Wing seed must be 32 bytes");
  const exp = shake256(seed, 96);
  const mlSeed = exp.subarray(0, 64); // d || z
  const skX = new Uint8Array(exp.subarray(64, 96));
  const { publicKey: ekPke, secretKey: dkM } = ml_kem768.keygen(mlSeed);
  const pkX = x25519PublicFromPrivate(skX);
  return {
    publicKey: concatBytes(ekPke, pkX),
    seed: new Uint8Array(seed),
    dkM,
    skX,
  };
}

/** The vault public key a vault seed derives (its secret parts are wiped). The family's own
 *  safety code is computed from this, never from a key the server names. */
export function vaultPublicKeyFromSeed(seed: Uint8Array): Uint8Array {
  const kp = xwingKeygenDerand(seed);
  zeroizeBytes(kp.seed);
  zeroizeBytes(kp.dkM);
  zeroizeBytes(kp.skX);
  return kp.publicKey;
}

export function xwingKeygen(): XWingKeyPair {
  const seed = crypto.getRandomValues(new Uint8Array(32));
  return xwingKeygenDerand(seed);
}

export function xwingEncapsDerand(
  pk: Uint8Array,
  eseed: Uint8Array,
): { ciphertext: Uint8Array; sharedSecret: Uint8Array } {
  if (pk.length !== XWING_PK_LEN || eseed.length !== 64) {
    throw new Error("invalid X-Wing encaps inputs");
  }
  const pkM = pk.subarray(0, MLKEM768_PK_LEN);
  const pkX = pk.subarray(MLKEM768_PK_LEN);
  const m = eseed.subarray(0, 32);
  const ekX = eseed.subarray(32, 64);
  const { cipherText: ctM, sharedSecret: ssM } = ml_kem768.encapsulate(pkM, m);
  const ctX = x25519PublicFromPrivate(ekX);
  const ssX = x25519ScalarMult(ekX, pkX);
  const sharedSecret = sha3_256(concatBytes(ssM, ssX, ctX, pkX, XWING_LABEL));
  return { ciphertext: concatBytes(ctM, ctX), sharedSecret };
}

export function xwingEncaps(pk: Uint8Array): { ciphertext: Uint8Array; sharedSecret: Uint8Array } {
  return xwingEncapsDerand(pk, crypto.getRandomValues(new Uint8Array(64)));
}

export function xwingDecaps(ct: Uint8Array, kpOrSeed: XWingKeyPair | Uint8Array): Uint8Array {
  if (ct.length !== XWING_CT_LEN) throw new Error("invalid X-Wing ciphertext length");
  const kp = kpOrSeed instanceof Uint8Array ? xwingKeygenDerand(kpOrSeed) : kpOrSeed;
  const ctM = ct.subarray(0, MLKEM768_CT_LEN);
  const ctX = ct.subarray(MLKEM768_CT_LEN);
  const ssM = ml_kem768.decapsulate(ctM, kp.dkM);
  const ssX = x25519ScalarMult(kp.skX, ctX);
  const pkX = kp.publicKey.subarray(MLKEM768_PK_LEN);
  return sha3_256(concatBytes(ssM, ssX, ctX, pkX, XWING_LABEL));
}

// --- WebCrypto HKDF, HMAC & AES-GCM wrappers ---------------------------------
export async function hmacSha256(key: Uint8Array, data: Uint8Array): Promise<Uint8Array> {
  const ck = await crypto.subtle.importKey(
    "raw",
    toArrayBuffer(key),
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["sign"],
  );
  return new Uint8Array(await crypto.subtle.sign("HMAC", ck, toArrayBuffer(data)));
}

export async function hkdfSha256(
  ikm: Uint8Array,
  salt: Uint8Array | null,
  info: Uint8Array,
  length: number,
): Promise<Uint8Array> {
  const base = await crypto.subtle.importKey("raw", toArrayBuffer(ikm), "HKDF", false, [
    "deriveBits",
  ]);
  const bits = await crypto.subtle.deriveBits(
    {
      name: "HKDF",
      hash: "SHA-256",
      salt: toArrayBuffer(salt ?? new Uint8Array(32)),
      info: toArrayBuffer(info),
    },
    base,
    length * 8,
  );
  return new Uint8Array(bits);
}

export async function aesGcmEncrypt(
  key32: Uint8Array,
  nonce12: Uint8Array,
  pt: Uint8Array,
  aad: Uint8Array,
): Promise<Uint8Array> {
  const ck = await crypto.subtle.importKey("raw", toArrayBuffer(key32), "AES-GCM", false, [
    "encrypt",
  ]);
  const ct = await crypto.subtle.encrypt(
    { name: "AES-GCM", iv: toArrayBuffer(nonce12), additionalData: toArrayBuffer(aad) },
    ck,
    toArrayBuffer(pt),
  );
  return new Uint8Array(ct);
}

export async function aesGcmDecrypt(
  key32: Uint8Array,
  nonce12: Uint8Array,
  ct: Uint8Array,
  aad: Uint8Array,
): Promise<Uint8Array> {
  const ck = await crypto.subtle.importKey("raw", toArrayBuffer(key32), "AES-GCM", false, [
    "decrypt",
  ]);
  const pt = await crypto.subtle.decrypt(
    { name: "AES-GCM", iv: toArrayBuffer(nonce12), additionalData: toArrayBuffer(aad) },
    ck,
    toArrayBuffer(ct),
  );
  return new Uint8Array(pt);
}

// --- RFC 9807 OPAQUE-P256-SHA256 + Argon2id (@noble/curves + @noble/hashes) --
export const OPAQUE_RECORD_VERSION = 0x02;
export const OPAQUE_RECORD_LEN = 130; // 0x02(1) || client_pub(33) || masking_key(32) || envelope(64)
export const OPAQUE_KE1_LEN = 98; // blinded(33) || client_nonce(32) || client_eph_pub(33)
export const OPAQUE_KE2_LEN = 259; // evaluated(33) || masking_nonce(32) || masked_response(97) || server_nonce(32) || server_eph_pub(33) || server_mac(32)
export const OPAQUE_KE3_LEN = 32; // client_mac(32)

export const OPAQUE_CONTEXT = utf8Bytes("dossiermd-opaque-v2");
export const OPAQUE_SERVER_IDENTITY = utf8Bytes("dossiermd-server");

export const ARGON2ID_T = 2;
export const ARGON2ID_M_KIB = 19456; // 19 MiB
export const ARGON2ID_P = 1;
export const ARGON2ID_DK_LEN = 32;

export type OpaqueKsf = "argon2id" | "identity";

const OPRF_HASH_DST = utf8Bytes("HashToGroup-OPRFV1-\x00-P256-SHA256");
const OPRF_FINALIZE_DST = utf8Bytes("Finalize-OPRFV1-\x00-P256-SHA256");
const OPAQUE_DERIVE_KEYPAIR_INFO = utf8Bytes("OPAQUE-DeriveDiffieHellmanKeyPair");
const SECRET_KEY_CHARS = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ";

function scalarToBytes32(s: bigint): Uint8Array {
  if (s <= 0n || s >= p256.Point.Fn.ORDER) {
    throw new Error("P-256 scalar out of range");
  }
  return p256.Point.Fn.toBytes(s);
}

function assertValidP256Point(bytes: Uint8Array, label: string): void {
  if (bytes.length !== 33 || (bytes[0] !== 0x02 && bytes[0] !== 0x03)) {
    throw new Error(`invalid ${label} P-256 point`);
  }
  const pt = p256.Point.fromBytes(bytes);
  if (pt.equals(p256.Point.ZERO)) {
    throw new Error(`${label} point at infinity`);
  }
}

function p256EcdhX(privBytes32: Uint8Array, pubBytes33: Uint8Array): Uint8Array {
  // Constant-time P-256 ECDH returning the 32-byte X coordinate (RFC 9807 §6.4).
  return p256.getSharedSecret(privBytes32, pubBytes33, true).subarray(1, 33);
}

function opaqueExpandLabel(
  secret: Uint8Array,
  label: Uint8Array,
  context: Uint8Array,
  length: number,
): Uint8Array {
  const fullLabel = concatBytes(utf8Bytes("OPAQUE-"), label);
  const hkdfLabel = concatBytes(
    u16be(length),
    new Uint8Array([fullLabel.length]),
    fullLabel,
    new Uint8Array([context.length]),
    context,
  );
  return hkdfExpand(nobleSha256, secret, hkdfLabel, length);
}

function cleartextCredentials(
  serverPub: Uint8Array,
  serverIdentity: Uint8Array,
  clientIdentity: Uint8Array,
): Uint8Array {
  return concatBytes(
    serverPub,
    u16be(serverIdentity.length),
    serverIdentity,
    u16be(clientIdentity.length),
    clientIdentity,
  );
}

function normalizeClientIdentity(userIdentity: string): Uint8Array {
  return utf8Bytes(userIdentity.trim().toLowerCase().normalize("NFKC"));
}

/** Generate a 31-character Client Secret Key (`DM3-XXXXXX-XXXXXX-XXXXXX-XXXXXX`, 120 bits). */
export function generateClientSecretKey(): string {
  const rnd = crypto.getRandomValues(new Uint8Array(24));
  const groups: string[] = [];
  for (let g = 0; g < 4; g++) {
    let part = "";
    for (let i = 0; i < 6; i++) part += SECRET_KEY_CHARS[rnd[g * 6 + i] & 31];
    groups.push(part);
  }
  return `DM3-${groups.join("-")}`;
}

export function normalizeClientSecretKey(secretKey?: string | null): Uint8Array {
  if (!secretKey) return new Uint8Array(0);
  const cleaned = secretKey
    .replace(/[^A-Za-z0-9]/g, "")
    .toUpperCase()
    .replace(/[^A-Z0-9]/g, "");
  return utf8Bytes(cleaned);
}

function oprfPasswordInput(password: string, secretKey?: string | null): Uint8Array {
  const pw = utf8Bytes(password.normalize("NFKC"));
  const sk = normalizeClientSecretKey(secretKey);
  if (sk.length === 0) return pw;
  return concatBytes(u16be(pw.length), pw, sk);
}

async function opaqueStretch(
  oprfOutput: Uint8Array,
  ksf: OpaqueKsf = "argon2id",
): Promise<Uint8Array> {
  if (ksf === "identity") {
    return new Uint8Array(oprfOutput);
  }
  return argon2idAsync(oprfOutput, new Uint8Array(16), {
    t: ARGON2ID_T,
    m: ARGON2ID_M_KIB,
    p: ARGON2ID_P,
    dkLen: ARGON2ID_DK_LEN,
  });
}

export async function oprfBlind(
  password: string,
  opts?: { secretKey?: string | null; detBlind?: bigint },
): Promise<{ blindScalar: bigint; blindedElement: Uint8Array }> {
  const input = oprfPasswordInput(password, opts?.secretKey);
  if (opts?.detBlind !== undefined) {
    scalarToBytes32(opts.detBlind);
    const inputPt = p256_hasher.hashToCurve(input, { DST: OPRF_HASH_DST });
    if (inputPt.equals(p256.Point.ZERO)) {
      throw new Error("OPRF input point at infinity");
    }
    return {
      blindScalar: opts.detBlind,
      blindedElement: inputPt.multiply(opts.detBlind).toBytes(true),
    };
  }
  const { blind, blinded } = p256_oprf.oprf.blind(input);
  return {
    blindScalar: p256.Point.Fn.fromBytes(blind),
    blindedElement: blinded,
  };
}

export async function oprfFinalize(
  password: string,
  blindScalar: bigint,
  evaluatedElement: Uint8Array,
  secretKey?: string | null,
): Promise<Uint8Array> {
  assertValidP256Point(evaluatedElement, "evaluatedElement");
  scalarToBytes32(blindScalar);
  const evalPt = p256.Point.fromBytes(evaluatedElement);
  const unblinded = evalPt.multiply(p256.Point.Fn.inv(blindScalar)).toBytes(true);
  const pwIn = oprfPasswordInput(password, secretKey);
  return nobleSha256(
    concatBytes(u16be(pwIn.length), pwIn, u16be(unblinded.length), unblinded, OPRF_FINALIZE_DST),
  );
}

export async function opaqueClientFinishRegistration(params: {
  password: string;
  blindScalar: bigint;
  evaluatedElement: Uint8Array;
  serverPublicKey: Uint8Array;
  userIdentity: string;
  secretKey?: string | null;
  ksf?: OpaqueKsf;
  clientIdentity?: Uint8Array;
  serverIdentity?: Uint8Array;
  detEnvNonce?: Uint8Array;
}): Promise<{ registrationRecord: Uint8Array; muk: Uint8Array; exportKey: Uint8Array }> {
  assertValidP256Point(params.serverPublicKey, "serverPublicKey");
  const envNonce = params.detEnvNonce ?? crypto.getRandomValues(new Uint8Array(32));
  if (envNonce.length !== 32) throw new Error("OPAQUE envelope nonce must be 32 bytes");

  const oprfOut = await oprfFinalize(
    params.password,
    params.blindScalar,
    params.evaluatedElement,
    params.secretKey,
  );
  const stretched = await opaqueStretch(oprfOut, params.ksf ?? "argon2id");
  const randomizedPwd = hkdfExtract(
    nobleSha256,
    concatBytes(oprfOut, stretched),
    new Uint8Array(0),
  );
  const maskingKey = hkdfExpand(nobleSha256, randomizedPwd, utf8Bytes("MaskingKey"), 32);
  const authKey = hkdfExpand(
    nobleSha256,
    randomizedPwd,
    concatBytes(envNonce, utf8Bytes("AuthKey")),
    32,
  );
  const exportKey = hkdfExpand(
    nobleSha256,
    randomizedPwd,
    concatBytes(envNonce, utf8Bytes("ExportKey")),
    32,
  );
  const seed = hkdfExpand(
    nobleSha256,
    randomizedPwd,
    concatBytes(envNonce, utf8Bytes("PrivateKey")),
    32,
  );
  const { secretKey: clientPriv, publicKey: clientPub } = p256_oprf.oprf.deriveKeyPair(
    seed,
    OPAQUE_DERIVE_KEYPAIR_INFO,
  );

  const serverId = params.serverIdentity ?? OPAQUE_SERVER_IDENTITY;
  const clientId = params.clientIdentity ?? normalizeClientIdentity(params.userIdentity);
  const cleartext = cleartextCredentials(params.serverPublicKey, serverId, clientId);
  const authTag = nobleHmac(nobleSha256, authKey, concatBytes(envNonce, cleartext));
  const envelope = concatBytes(envNonce, authTag);
  const registrationRecord = concatBytes(
    new Uint8Array([OPAQUE_RECORD_VERSION]),
    clientPub,
    maskingKey,
    envelope,
  );
  const muk = nobleHkdf(
    nobleSha256,
    exportKey,
    undefined,
    utf8Bytes("dm-muk-from-opaque-export-v2"),
    32,
  );

  zeroizeBytes(oprfOut);
  zeroizeBytes(stretched);
  zeroizeBytes(randomizedPwd);
  zeroizeBytes(authKey);
  zeroizeBytes(seed);
  zeroizeBytes(clientPriv);

  return { registrationRecord, muk, exportKey };
}

export interface OpaqueClientLoginState {
  password: string;
  secretKey?: string | null;
  userIdentity: string;
  clientIdentity?: Uint8Array;
  serverIdentity?: Uint8Array;
  context?: Uint8Array;
  blindScalar: bigint;
  clientNonce: Uint8Array;
  clientEphPriv: Uint8Array;
  ke1: Uint8Array;
  ksf: OpaqueKsf;
}

export async function opaqueClientStartLogin(params: {
  password: string;
  userIdentity: string;
  secretKey?: string | null;
  ksf?: OpaqueKsf;
  clientIdentity?: Uint8Array;
  serverIdentity?: Uint8Array;
  context?: Uint8Array;
  detBlind?: bigint;
  detNonce?: Uint8Array;
  detEphPriv?: bigint | Uint8Array;
}): Promise<OpaqueClientLoginState> {
  const { blindScalar, blindedElement } = await oprfBlind(params.password, {
    secretKey: params.secretKey,
    detBlind: params.detBlind,
  });
  const clientNonce = params.detNonce ?? crypto.getRandomValues(new Uint8Array(32));
  if (clientNonce.length !== 32) throw new Error("OPAQUE client nonce must be 32 bytes");
  const clientEphPriv =
    params.detEphPriv !== undefined
      ? params.detEphPriv instanceof Uint8Array
        ? new Uint8Array(params.detEphPriv)
        : scalarToBytes32(params.detEphPriv)
      : p256.utils.randomSecretKey();
  const clientEphPub = p256.getPublicKey(clientEphPriv, true);
  return {
    password: params.password,
    secretKey: params.secretKey,
    userIdentity: params.userIdentity,
    clientIdentity: params.clientIdentity,
    serverIdentity: params.serverIdentity,
    context: params.context,
    blindScalar,
    clientNonce,
    clientEphPriv,
    ke1: concatBytes(blindedElement, clientNonce, clientEphPub),
    ksf: params.ksf ?? "argon2id",
  };
}

export async function opaqueClientFinishLogin(
  state: OpaqueClientLoginState,
  ke2: Uint8Array,
): Promise<{ ke3: Uint8Array; muk: Uint8Array; sessionKey: Uint8Array; exportKey: Uint8Array }> {
  if (ke2.length !== OPAQUE_KE2_LEN) throw new Error("invalid KE2 length");
  const evaluated = ke2.subarray(0, 33);
  const maskingNonce = ke2.subarray(33, 65);
  const maskedResponse = ke2.subarray(65, 162); // 97 B = server_pub(33) + envelope(64)
  const serverEphPub = ke2.subarray(194, 227);
  const serverMac = ke2.subarray(227, 259);
  const ke2WithoutMac = ke2.subarray(0, 227);

  const oprfOut = await oprfFinalize(state.password, state.blindScalar, evaluated, state.secretKey);
  const stretched = await opaqueStretch(oprfOut, state.ksf);
  const randomizedPwd = hkdfExtract(
    nobleSha256,
    concatBytes(oprfOut, stretched),
    new Uint8Array(0),
  );
  const maskingKey = hkdfExpand(nobleSha256, randomizedPwd, utf8Bytes("MaskingKey"), 32);
  const pad = hkdfExpand(
    nobleSha256,
    maskingKey,
    concatBytes(maskingNonce, utf8Bytes("CredentialResponsePad")),
    97,
  );
  const unmasked = new Uint8Array(97);
  for (let i = 0; i < 97; i++) unmasked[i] = maskedResponse[i] ^ pad[i];

  const serverStaticPub = unmasked.subarray(0, 33);
  const envelope = unmasked.subarray(33, 97);
  const envNonce = envelope.subarray(0, 32);
  const authTag = envelope.subarray(32, 64);

  let authKey: Uint8Array | null = null;
  let seed: Uint8Array | null = null;
  let clientStaticPriv: Uint8Array | null = null;
  let dh1: Uint8Array | null = null;
  let dh2: Uint8Array | null = null;
  let dh3: Uint8Array | null = null;
  let prk: Uint8Array | null = null;
  let handshakeSecret: Uint8Array | null = null;
  let km2: Uint8Array | null = null;
  let km3: Uint8Array | null = null;

  try {
    assertValidP256Point(serverStaticPub, "serverStaticPub");
    assertValidP256Point(serverEphPub, "serverEphPub");

    authKey = hkdfExpand(
      nobleSha256,
      randomizedPwd,
      concatBytes(envNonce, utf8Bytes("AuthKey")),
      32,
    );
    const exportKey = hkdfExpand(
      nobleSha256,
      randomizedPwd,
      concatBytes(envNonce, utf8Bytes("ExportKey")),
      32,
    );
    seed = hkdfExpand(
      nobleSha256,
      randomizedPwd,
      concatBytes(envNonce, utf8Bytes("PrivateKey")),
      32,
    );
    const kp = p256_oprf.oprf.deriveKeyPair(seed, OPAQUE_DERIVE_KEYPAIR_INFO);
    clientStaticPriv = kp.secretKey;

    const ctx = state.context ?? OPAQUE_CONTEXT;
    const serverId = state.serverIdentity ?? OPAQUE_SERVER_IDENTITY;
    const clientId = state.clientIdentity ?? normalizeClientIdentity(state.userIdentity);

    const cleartext = cleartextCredentials(serverStaticPub, serverId, clientId);
    const expectedTag = nobleHmac(nobleSha256, authKey, concatBytes(envNonce, cleartext));
    if (!constantTimeEqual(authTag, expectedTag)) {
      throw new Error("OPAQUE envelope authentication failed");
    }

    dh1 = p256EcdhX(state.clientEphPriv, serverEphPub);
    dh2 = p256EcdhX(state.clientEphPriv, serverStaticPub);
    dh3 = p256EcdhX(clientStaticPriv, serverEphPub);

    const preamble = concatBytes(
      utf8Bytes("OPAQUEv1-"),
      u16be(ctx.length),
      ctx,
      u16be(clientId.length),
      clientId,
      state.ke1,
      u16be(serverId.length),
      serverId,
      ke2WithoutMac,
    );
    prk = hkdfExtract(nobleSha256, concatBytes(dh1, dh2, dh3), new Uint8Array(0));
    const preambleHash = nobleSha256(preamble);
    handshakeSecret = opaqueExpandLabel(prk, utf8Bytes("HandshakeSecret"), preambleHash, 32);
    const sessionKey = opaqueExpandLabel(prk, utf8Bytes("SessionKey"), preambleHash, 32);
    km2 = opaqueExpandLabel(handshakeSecret, utf8Bytes("ServerMAC"), new Uint8Array(0), 32);
    km3 = opaqueExpandLabel(handshakeSecret, utf8Bytes("ClientMAC"), new Uint8Array(0), 32);

    const expectedServerMac = nobleHmac(nobleSha256, km2, preambleHash);
    if (!constantTimeEqual(serverMac, expectedServerMac)) {
      throw new Error("OPAQUE server MAC failed");
    }
    const ke3 = nobleHmac(nobleSha256, km3, nobleSha256(concatBytes(preamble, serverMac)));
    const muk = nobleHkdf(
      nobleSha256,
      exportKey,
      undefined,
      utf8Bytes("dm-muk-from-opaque-export-v2"),
      32,
    );
    return { ke3, muk, sessionKey, exportKey };
  } finally {
    zeroizeBytes(oprfOut);
    zeroizeBytes(stretched);
    zeroizeBytes(randomizedPwd);
    zeroizeBytes(maskingKey);
    zeroizeBytes(pad);
    zeroizeBytes(authKey);
    zeroizeBytes(seed);
    zeroizeBytes(clientStaticPriv);
    zeroizeBytes(dh1);
    zeroizeBytes(dh2);
    zeroizeBytes(dh3);
    zeroizeBytes(prk);
    zeroizeBytes(handshakeSecret);
    zeroizeBytes(km2);
    zeroizeBytes(km3);
  }
}

export async function wrapUserPrivateBundle(params: {
  muk: Uint8Array;
  xwingSeed: Uint8Array;
  ed25519Seed: Uint8Array;
  userId: string;
  detNonce?: Uint8Array;
}): Promise<Uint8Array> {
  const key = await hkdfSha256(
    params.muk,
    null,
    utf8Bytes(`dm-user-bundle-v1|${params.userId}`),
    32,
  );
  const nonce = params.detNonce ?? crypto.getRandomValues(new Uint8Array(12));
  const aad = utf8Bytes(`user_keys:${params.userId}`);
  const ct = await aesGcmEncrypt(
    key,
    nonce,
    concatBytes(params.xwingSeed, params.ed25519Seed),
    aad,
  );
  return concatBytes(new Uint8Array([1]), nonce, ct);
}

export async function unwrapUserPrivateBundle(
  muk: Uint8Array,
  wrapped: Uint8Array,
  userId: string,
): Promise<{ xwingSeed: Uint8Array; ed25519Seed: Uint8Array }> {
  if (wrapped.length !== 93 || wrapped[0] !== 1) throw new Error("invalid wrapped user bundle");
  const key = await hkdfSha256(muk, null, utf8Bytes(`dm-user-bundle-v1|${userId}`), 32);
  const aad = utf8Bytes(`user_keys:${userId}`);
  const pt = await aesGcmDecrypt(key, wrapped.subarray(1, 13), wrapped.subarray(13), aad);
  return { xwingSeed: pt.subarray(0, 32), ed25519Seed: pt.subarray(32, 64) };
}

// --- Recovery Key Wrap (`0x04` Argon2id, 173 bytes) --------------------------
export const RECOVERY_WRAP_V4_VERSION = 0x04;
export const RECOVERY_WRAP_V4_BLOB_LEN = 1 + 16 + 12 + 128 + 16; // 173 bytes

// One rule for a typed or pasted recovery phrase on every platform: server
// `app/security/opaque.py` `normalize_recovery_key` ↔ Android `TnoCrypto.normalizeRecoveryKey`
// ↔ iOS `TnoCrypto.normalizeRecoveryKey`, pinned by `recovery_phrase_normalization` in
// tests/fixtures/tno_crypto_vectors_v1.json. NFKC, then split on this explicit separator set
// (Unicode White_Space plus U+200B and the byte-order mark U+FEFF; never `\s`, whose set
// differs per language) and drop empty words, then lowercase ASCII A-Z only.
const RECOVERY_PHRASE_SEPARATORS =
  /[\t\n\v\f\r \u0085\u00a0\u1680\u2000-\u200b\u2028\u2029\u202f\u205f\u3000\ufeff]+/;

export function normalizeRecoveryKey(recoveryKey: string): string {
  return recoveryKey
    .normalize("NFKC")
    .split(RECOVERY_PHRASE_SEPARATORS)
    .filter(Boolean)
    .join(" ")
    .replace(/[A-Z]/g, (c) => c.toLowerCase());
}

export async function wrapVaultToRecoveryKey(params: {
  recoveryKey: string;
  familyId: string;
  bundle128: Uint8Array;
  detSalt?: Uint8Array;
  detNonce?: Uint8Array;
}): Promise<Uint8Array> {
  if (params.bundle128.length !== 128) {
    throw new Error("Recovery Key wrap expects a 128-byte vault bundle");
  }
  const normalized = normalizeRecoveryKey(params.recoveryKey);
  if (!normalized) throw new Error("Recovery Key must not be empty");
  const salt = params.detSalt ?? crypto.getRandomValues(new Uint8Array(16));
  const nonce = params.detNonce ?? crypto.getRandomValues(new Uint8Array(12));
  if (salt.length !== 16) throw new Error("Recovery Key salt must be 16 bytes");
  if (nonce.length !== 12) throw new Error("Recovery Key nonce must be 12 bytes");

  const familyIdStr = params.familyId.trim().toLowerCase();
  const aad = utf8Bytes(`dm-recovery-v4:${familyIdStr}`);
  const key = await argon2idAsync(utf8Bytes(normalized), salt, {
    t: ARGON2ID_T,
    m: ARGON2ID_M_KIB,
    p: ARGON2ID_P,
    dkLen: ARGON2ID_DK_LEN,
  });
  try {
    const ct = await aesGcmEncrypt(key, nonce, params.bundle128, aad);
    return concatBytes(new Uint8Array([RECOVERY_WRAP_V4_VERSION]), salt, nonce, ct);
  } finally {
    zeroizeBytes(key);
  }
}

export async function unwrapVaultFromRecoveryKey(params: {
  recoveryKey: string;
  familyId: string;
  wrapped: Uint8Array;
}): Promise<Uint8Array> {
  if (
    params.wrapped.length !== RECOVERY_WRAP_V4_BLOB_LEN ||
    params.wrapped[0] !== RECOVERY_WRAP_V4_VERSION
  ) {
    throw new Error("invalid 0x04 Recovery Key wrapped bundle");
  }
  const normalized = normalizeRecoveryKey(params.recoveryKey);
  if (!normalized) throw new Error("Recovery Key must not be empty");
  const salt = params.wrapped.subarray(1, 17);
  const nonce = params.wrapped.subarray(17, 29);
  const ct = params.wrapped.subarray(29);
  const familyIdStr = params.familyId.trim().toLowerCase();
  const aad = utf8Bytes(`dm-recovery-v4:${familyIdStr}`);
  const key = await argon2idAsync(utf8Bytes(normalized), salt, {
    t: ARGON2ID_T,
    m: ARGON2ID_M_KIB,
    p: ARGON2ID_P,
    dkLen: ARGON2ID_DK_LEN,
  });
  try {
    return await aesGcmDecrypt(key, nonce, ct, aad);
  } finally {
    zeroizeBytes(key);
  }
}

// --- Signed Epoch Verification & X-Vault-Grant -------------------------------
export interface SignedGrantEpochWire {
  kid: string;
  issued_at: number;
  expires_at: number;
  public_key: string;
  issuer_public_key: string;
  signature: string;
}

export interface VaultKeyBundle {
  familyId: string;
  keyEpoch: number;
  dkStandard: Uint8Array;
  dkPrivate?: Uint8Array | null;
  privVaultSeed?: Uint8Array | null;
  privVaultPrivateSeed?: Uint8Array | null;
  /** The device holds no private key at all, as opposed to not sending it yet. */
  noPrivateKey?: boolean;
}

export function uuidToBytes(id: string): Uint8Array {
  return hexToBytes(id.replace(/-/g, ""));
}

export async function verifyGrantEpoch(
  epoch: SignedGrantEpochWire,
  pinnedIssuerPublicKey?: Uint8Array,
  nowSec?: number,
): Promise<Uint8Array> {
  const pk = b64uDecode(epoch.public_key);
  const issuer = b64uDecode(epoch.issuer_public_key);
  const sig = b64uDecode(epoch.signature);
  if (pinnedIssuerPublicKey && !constantTimeEqual(issuer, pinnedIssuerPublicKey)) {
    throw new Error("grant epoch issuer key mismatch");
  }
  if (
    !Number.isFinite(epoch.issued_at) ||
    !Number.isFinite(epoch.expires_at) ||
    epoch.issued_at <= 0 ||
    epoch.issued_at > epoch.expires_at ||
    epoch.expires_at - epoch.issued_at > 86400
  ) {
    throw new Error("invalid grant epoch lifetime");
  }
  const msg = concatBytes(
    utf8Bytes("dm-grant-epoch-v1|"),
    utf8Bytes(epoch.kid),
    u64be(epoch.issued_at),
    u64be(epoch.expires_at),
    pk,
  );
  if (!(await ed25519Verify(issuer, msg, sig))) {
    throw new Error("invalid grant epoch signature");
  }
  const ts = nowSec ?? Math.floor(Date.now() / 1000);
  if (ts < epoch.issued_at - 300 || ts > epoch.expires_at + 300) {
    throw new Error("grant epoch outside validity window");
  }
  return pk;
}

export async function sealVaultGrant(params: {
  epoch: SignedGrantEpochWire;
  bundle: VaultKeyBundle;
  bearerToken: string;
  method: string;
  path: string;
  timestamp: number;
  pinnedIssuerPublicKey?: Uint8Array;
  detEseed?: Uint8Array;
  detNonce?: Uint8Array;
}): Promise<string> {
  const epochPk = await verifyGrantEpoch(
    params.epoch,
    params.pinnedIssuerPublicKey,
    params.timestamp,
  );
  const { ciphertext: kemCt, sharedSecret } = params.detEseed
    ? xwingEncapsDerand(epochPk, params.detEseed)
    : xwingEncaps(epochPk);

  const tokenHash = await sha256(utf8Bytes(params.bearerToken));
  const cleanPath = params.path.split("?")[0];
  const aad = concatBytes(
    utf8Bytes("dm-vault-grant-v1|"),
    utf8Bytes(params.epoch.kid),
    u64be(params.timestamp),
    tokenHash,
    utf8Bytes(`|${params.method.trim().toUpperCase()}|${cleanPath}`),
  );
  const aeadKey = await hkdfSha256(
    sharedSecret,
    null,
    concatBytes(utf8Bytes("dm-grant-aead-v1|"), aad),
    32,
  );

  let flags = 0;
  const parts: Uint8Array[] = [params.bundle.dkStandard];
  if (params.bundle.dkPrivate) {
    flags |= 0x01;
    parts.push(params.bundle.dkPrivate);
  }
  if (params.bundle.privVaultSeed) {
    flags |= 0x02;
    parts.push(params.bundle.privVaultSeed);
  }
  if (params.bundle.privVaultPrivateSeed) {
    flags |= 0x04;
    parts.push(params.bundle.privVaultPrivateSeed);
  }
  if (params.bundle.noPrivateKey) flags |= 0x08;
  const header = concatBytes(
    new Uint8Array([1]),
    uuidToBytes(params.bundle.familyId),
    u16be(params.bundle.keyEpoch),
    new Uint8Array([flags]),
  );
  const nonce = params.detNonce ?? crypto.getRandomValues(new Uint8Array(12));
  const ct = await aesGcmEncrypt(aeadKey, nonce, concatBytes(header, ...parts), aad);
  return b64uEncode(
    concatBytes(
      new Uint8Array([1]),
      utf8Bytes(params.epoch.kid),
      u64be(params.timestamp),
      kemCt,
      nonce,
      ct,
    ),
  );
}

// --- Envelope v2.1, v3 & Blind Index (client verification & VK_Journal) ------
/**
 * An encrypted field's context: `label:rowId|column` (ADR-0067). Twin of the server's
 * `app/security/field_aad.py` `field_context_str`, Android `TnoCrypto.fieldContext` and iOS
 * `TnoCrypto.fieldContext`, pinned by `field_context` in tests/fixtures/tno_crypto_vectors_v1.json.
 * Binding the column means a blob moved to a sibling column of the same row fails to decrypt.
 */
export function fieldContext(label: string, rowId: string, column: string): string {
  if (!/^[a-z][a-z0-9_-]*$/.test(label)) throw new Error("invalid AAD label");
  if (!/^[a-z][a-z0-9_]*$/.test(column)) throw new Error("invalid AAD column");
  if (rowId === "" || rowId.includes("|")) throw new Error("invalid AAD row id");
  return `${label}:${rowId}|${column}`;
}

export async function decryptEnvelopeV21(params: {
  familyId: string;
  slotKey: Uint8Array;
  blob: Uint8Array;
  context: string;
}): Promise<Uint8Array> {
  if (params.blob.length < 32 || params.blob[0] !== 0x21) throw new Error("not Envelope v2.1");
  const header = params.blob.subarray(0, 4);
  const baseAad = utf8Bytes(`${params.familyId}|${params.context}`);
  const fullAad = concatBytes(header, utf8Bytes("|"), baseAad);
  const subkey = await hkdfSha256(
    params.slotKey,
    null,
    concatBytes(utf8Bytes("dossiermd/envelope/v2.1|"), fullAad),
    32,
  );
  return aesGcmDecrypt(subkey, params.blob.subarray(4, 16), params.blob.subarray(16), fullAad);
}

export async function decapsulateBatchDek(params: {
  kemCiphertext: Uint8Array;
  commitTag: Uint8Array;
  keypair: XWingKeyPair | Uint8Array;
  familyId: string;
  batchId: string;
  slot?: number;
}): Promise<Uint8Array> {
  const slot = params.slot ?? 1;
  const ss = xwingDecaps(params.kemCiphertext, params.keypair);
  const binding = concatBytes(
    utf8Bytes(`${params.familyId}|`),
    new Uint8Array([slot]),
    uuidToBytes(params.batchId),
  );
  const [batchDek, expectedCommit] = await Promise.all([
    hkdfSha256(ss, null, concatBytes(utf8Bytes("dossiermd/envelope/v3/batch-dek|"), binding), 32),
    hkdfSha256(
      ss,
      null,
      concatBytes(utf8Bytes("dossiermd/envelope/v3/batch-commit|"), binding),
      32,
    ),
  ]);
  if (!constantTimeEqual(params.commitTag, expectedCommit)) {
    throw new Error("Envelope v3 batch commit tag mismatch");
  }
  return batchDek;
}

export async function decryptEnvelopeV3(params: {
  familyId: string;
  batchDek: Uint8Array;
  blob: Uint8Array;
  context: string;
}): Promise<Uint8Array> {
  if (params.blob.length < 46 || params.blob[0] !== 0x03) throw new Error("not Envelope v3");
  const header = params.blob.subarray(0, 18);
  const baseAad = utf8Bytes(`${params.familyId}|${params.context}`);
  const fullAad = concatBytes(header, utf8Bytes("|"), baseAad);
  const subkey = await hkdfSha256(
    params.batchDek,
    null,
    concatBytes(utf8Bytes("dossiermd/envelope/v3/row|"), fullAad),
    32,
  );
  return aesGcmDecrypt(subkey, params.blob.subarray(18, 30), params.blob.subarray(30), fullAad);
}

export async function computeBlindIndex(
  dkStandard: Uint8Array,
  domain: string,
  value: string,
): Promise<string> {
  const key = await hkdfSha256(dkStandard, null, utf8Bytes(`dossiermd/blind-index/v1|${domain}`), 32);
  const mac = await hmacSha256(key, utf8Bytes(value.trim().toLowerCase()));
  return bytesToHex(mac);
}

// --- X-Wing Key Wrapping & 72h Recovery Escrow -------------------------------
export async function wrapKeyToXwing(
  recipientPubKey: Uint8Array,
  secretBytes: Uint8Array,
  aad: Uint8Array,
): Promise<Uint8Array> {
  if (secretBytes.length < 32 || secretBytes.length > 256) {
    throw new Error("secretBytes must be between 32 and 256 bytes");
  }
  const { ciphertext: ct, sharedSecret: ss } = xwingEncaps(recipientPubKey);
  const wrapKey = await hkdfSha256(
    ss,
    null,
    concatBytes(utf8Bytes("dm-xwing-keywrap-v3|"), aad),
    32,
  );
  const nonce = crypto.getRandomValues(new Uint8Array(12));
  const body = await aesGcmEncrypt(wrapKey, nonce, secretBytes, aad);
  return concatBytes(ct, nonce, body);
}

export async function unwrapKeyFromXwing(
  recipientKeypair: XWingKeyPair | Uint8Array,
  wrapped: Uint8Array,
  aad: Uint8Array,
): Promise<Uint8Array> {
  if (wrapped.length < XWING_CT_LEN + 12 + 32 + 16) {
    throw new Error("invalid X-Wing wrapped bundle length");
  }
  const ct = wrapped.subarray(0, XWING_CT_LEN);
  const nonce = wrapped.subarray(XWING_CT_LEN, XWING_CT_LEN + 12);
  const body = wrapped.subarray(XWING_CT_LEN + 12);
  const ss = xwingDecaps(ct, recipientKeypair);
  const wrapKey = await hkdfSha256(
    ss,
    null,
    concatBytes(utf8Bytes("dm-xwing-keywrap-v3|"), aad),
    32,
  );
  return aesGcmDecrypt(wrapKey, nonce, body, aad);
}

/** The bytes a family-key wrap's Ed25519 signature covers:
 *  `dm-fmk-sig-v3|fmk:v3:<family>:<user>:<epoch>|` followed by the wrapped bytes. */
export function familyKeyWrapAad(familyId: string, userId: string, keyEpoch: number): Uint8Array {
  return utf8Bytes(`fmk:v3:${familyId}:${userId}:${keyEpoch}`);
}

export function familyKeyWrapSignedMessage(aad: Uint8Array, wrappedVk: Uint8Array): Uint8Array {
  return concatBytes(utf8Bytes("dm-fmk-sig-v3|"), aad, utf8Bytes("|"), wrappedVk);
}

/**
 * The proof a password reset presents for one family (server `_possession_tag`):
 * `HMAC-SHA256(ss, "dm-reset-pop-v1|<family>|<user>|<epoch>|" || SHA256(pub_user_kem || wrapped_vk))`
 * where `ss` is the secret only the family's vault private key can decapsulate from the
 * server's challenge. Binds the new public key and the new wrap it authorizes.
 */
type PossessionProofParams = {
  possessionChallenge: Uint8Array;
  privVaultSeed: Uint8Array;
  familyId: string;
  userId: string;
  keyEpoch: number;
  pubUserKem: Uint8Array;
  wrappedVk: Uint8Array;
};

async function possessionProof(domain: string, params: PossessionProofParams): Promise<Uint8Array> {
  const ss = xwingDecaps(params.possessionChallenge, params.privVaultSeed);
  try {
    const binding = await sha256(concatBytes(params.pubUserKem, params.wrappedVk));
    return await hmacSha256(
      ss,
      concatBytes(
        utf8Bytes(`${domain}|${params.familyId}|${params.userId}|${params.keyEpoch}|`),
        binding,
      ),
    );
  } finally {
    zeroizeBytes(ss);
  }
}

export async function resetPossessionProof(params: PossessionProofParams): Promise<Uint8Array> {
  return possessionProof("dm-reset-pop-v1", params);
}

/** Proof that this device opened a restored family's vault key, for its one-time claim link.
 *  Twin of the server's `app/services/family_claim.py` `possession_tag`. */
export async function claimPossessionProof(params: PossessionProofParams): Promise<Uint8Array> {
  return possessionProof("dm-claim-pop-v1", params);
}

export const DEFAULT_RECOVERY_ESCROW_DELAY_SECONDS = 259_200; // 72 hours
export const RECOVERY_ESCROW_V4_BLOB_LEN = XWING_CT_LEN + 12 + 138 + 16; // 1286 bytes

const BASE32_RFC4648 = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567";

function rfc4648Base32Encode(bytes: Uint8Array): string {
  let out = "";
  let bits = 0;
  let value = 0;
  for (let i = 0; i < bytes.length; i++) {
    value = (value << 8) | bytes[i];
    bits += 8;
    while (bits >= 5) {
      out += BASE32_RFC4648[(value >>> (bits - 5)) & 31];
      bits -= 5;
    }
  }
  if (bits > 0) {
    out += BASE32_RFC4648[(value << (5 - bits)) & 31];
  }
  return out;
}

/**
 * Compute the 32-character human-verifiable server-key fingerprint:
 * `RFC4648-base32(SHA-256("dm-server-keys-v1|" || issuer_pk(32) || pub_recovery(1216)))[:32]`,
 * formatted as 8 groups of 4 joined by `-`.
 *
 * Twin: Android `TnoCrypto.serverKeyFingerprint` ↔ iOS `TnoCrypto.serverKeyFingerprint`.
 */
export async function serverKeyFingerprint(
  issuerPk: Uint8Array,
  pubRecovery: Uint8Array,
): Promise<string> {
  if (issuerPk.length !== 32) throw new Error("issuerPk must be 32 bytes");
  if (pubRecovery.length !== XWING_PK_LEN) throw new Error("pubRecovery must be 1216 bytes");
  const digest = await sha256(
    concatBytes(utf8Bytes("dm-server-keys-v1|"), issuerPk, pubRecovery),
  );
  const raw32 = rfc4648Base32Encode(digest).slice(0, 32);
  return raw32.match(/.{1,4}/g)!.join("-");
}

/**
 * Contact hash bound inside a v4 recovery escrow blob:
 * `SHA-256("dm-recovery-contact-v1|" || NFKC(lower(trim(email))) UTF-8)`.
 */
export async function recoveryContactHash(email: string): Promise<Uint8Array> {
  const normalized = email.trim().toLowerCase().normalize("NFKC");
  if (!normalized) throw new Error("recovery contact email required");
  return sha256(utf8Bytes(`dm-recovery-contact-v1|${normalized}`));
}

export async function sealTier1ToRecovery(params: {
  pubRecovery: Uint8Array;
  familyId: string;
  ownerUserId: string;
  email: string;
  dkStandard: Uint8Array;
  privVaultSeed: Uint8Array;
  minDelaySeconds?: number;
  detEseed?: Uint8Array;
  detNonce?: Uint8Array;
}): Promise<Uint8Array> {
  if (params.pubRecovery.length !== XWING_PK_LEN) throw new Error("invalid Pub_Recovery length");
  if (params.dkStandard.length !== 32 || params.privVaultSeed.length !== 32) {
    throw new Error("Tier-1 escrow expects 32B dkStandard + 32B privVaultSeed");
  }
  const familyIdStr = params.familyId.trim().toLowerCase();
  const ownerUserIdStr = params.ownerUserId.trim().toLowerCase();
  const familyIdBytes = uuidToBytes(familyIdStr);
  const ownerUserIdBytes = uuidToBytes(ownerUserIdStr);
  if (familyIdBytes.length !== 16 || ownerUserIdBytes.length !== 16) {
    throw new Error("invalid UUID for recovery escrow");
  }
  const minDelaySeconds = params.minDelaySeconds ?? DEFAULT_RECOVERY_ESCROW_DELAY_SECONDS;
  if (!Number.isInteger(minDelaySeconds) || minDelaySeconds < 0 || minDelaySeconds > 0xffffffff) {
    throw new Error("invalid minDelaySeconds");
  }
  const contactHash = await recoveryContactHash(params.email);
  const plaintext = concatBytes(
    utf8Bytes("DMRE"),
    new Uint8Array([0x04, 0x00]),
    familyIdBytes,
    ownerUserIdBytes,
    contactHash,
    u32be(minDelaySeconds),
    params.dkStandard,
    params.privVaultSeed,
  );
  const { ciphertext: ct, sharedSecret: ss } = params.detEseed
    ? xwingEncapsDerand(params.pubRecovery, params.detEseed)
    : xwingEncaps(params.pubRecovery);
  const key = await hkdfSha256(ss, null, utf8Bytes(`dm-recovery-escrow-v4|${familyIdStr}`), 32);
  const nonce = params.detNonce ?? crypto.getRandomValues(new Uint8Array(12));
  const aad = utf8Bytes(`recovery-hsm:v4:${familyIdStr}:${ownerUserIdStr}`);
  const body = await aesGcmEncrypt(key, nonce, plaintext, aad);
  plaintext.fill(0);
  return concatBytes(ct, nonce, body);
}

export async function unsealTier1FromRecoveryRelease(params: {
  clientRecKeypair: XWingKeyPair | Uint8Array;
  familyId: string;
  holdId: string;
  sealedBundle: Uint8Array;
}): Promise<{ dkStandard: Uint8Array; privVaultSeed: Uint8Array }> {
  if (params.sealedBundle.length !== XWING_CT_LEN + 12 + 64 + 16) {
    throw new Error("invalid released recovery bundle length");
  }
  const familyIdStr = params.familyId.trim().toLowerCase();
  const holdIdStr = params.holdId.trim();
  const ct = params.sealedBundle.subarray(0, XWING_CT_LEN);
  const nonce = params.sealedBundle.subarray(XWING_CT_LEN, XWING_CT_LEN + 12);
  const body = params.sealedBundle.subarray(XWING_CT_LEN + 12);
  const ss = xwingDecaps(ct, params.clientRecKeypair);
  const key = await hkdfSha256(
    ss,
    null,
    utf8Bytes(`dm-recovery-release-v4|${familyIdStr}|${holdIdStr}`),
    32,
  );
  const aad = utf8Bytes(`recovery-release:v4:${familyIdStr}:${holdIdStr}`);
  const pt = await aesGcmDecrypt(key, nonce, body, aad);
  return { dkStandard: pt.subarray(0, 32), privVaultSeed: pt.subarray(32, 64) };
}

/**
 * Open the one-hour grant a released 72-hour recovery returns (server
 * `password_reset_hold.seal_recovery_grant`): `X-Wing ct || nonce || AES-GCM`, keyed by
 * `HKDF-SHA256(ss, info = "dm-recovery-grant-v1|" || ctx)` with AAD `ctx` =
 * `recovery-grant:v1:<user_id>:<hold_id>`. Only the device key the hold was started with opens it.
 * Twin: Android `TnoCrypto.unsealRecoveryGrant` ↔ iOS `TnoCrypto.unsealRecoveryGrant`; vector in
 * `tests/fixtures/recovery_escrow_v1.json` `grant_unseal`.
 */
export async function unsealRecoveryGrant(params: {
  clientRecKeypair: XWingKeyPair | Uint8Array;
  userId: string;
  holdId: string;
  sealedGrant: Uint8Array;
}): Promise<string> {
  if (params.sealedGrant.length < XWING_CT_LEN + 12 + 16 + 1) {
    throw new Error("invalid recovery grant length");
  }
  const ct = params.sealedGrant.subarray(0, XWING_CT_LEN);
  const nonce = params.sealedGrant.subarray(XWING_CT_LEN, XWING_CT_LEN + 12);
  const body = params.sealedGrant.subarray(XWING_CT_LEN + 12);
  const context = utf8Bytes(
    `recovery-grant:v1:${params.userId.trim().toLowerCase()}:${params.holdId.trim().toLowerCase()}`,
  );
  const ss = xwingDecaps(ct, params.clientRecKeypair);
  try {
    const key = await hkdfSha256(ss, null, concatBytes(utf8Bytes("dm-recovery-grant-v1|"), context), 32);
    const pt = await aesGcmDecrypt(key, nonce, body, context);
    return new TextDecoder("ascii").decode(pt);
  } finally {
    zeroizeBytes(ss);
  }
}

// --- Slot 0x04 Client-Only Personal Diary (`VK_Journal`) ---------------------
export const SLOT_JOURNAL = 0x04;

export async function wrapVkJournal(params: {
  muk: Uint8Array;
  vkJournal: Uint8Array;
  userId: string;
  detNonce?: Uint8Array;
}): Promise<Uint8Array> {
  if (params.muk.length !== 32 || params.vkJournal.length !== 32) {
    throw new Error("expected 32-byte MUK and vkJournal");
  }
  const key = await hkdfSha256(
    params.muk,
    null,
    utf8Bytes(`dm-vk-journal-wrap-v1|${params.userId}`),
    32,
  );
  const nonce = params.detNonce ?? crypto.getRandomValues(new Uint8Array(12));
  const aad = utf8Bytes(`vk_journal:${params.userId}`);
  const ct = await aesGcmEncrypt(key, nonce, params.vkJournal, aad);
  return concatBytes(new Uint8Array([1]), nonce, ct);
}

export async function unwrapVkJournal(
  muk: Uint8Array,
  wrapped: Uint8Array,
  userId: string,
): Promise<Uint8Array> {
  if (wrapped.length !== 61 || wrapped[0] !== 1) throw new Error("invalid wrapped vk_journal");
  const key = await hkdfSha256(muk, null, utf8Bytes(`dm-vk-journal-wrap-v1|${userId}`), 32);
  const aad = utf8Bytes(`vk_journal:${userId}`);
  return aesGcmDecrypt(key, wrapped.subarray(1, 13), wrapped.subarray(13), aad);
}

export async function deriveFallbackVkJournal(
  xwingSeed: Uint8Array,
  userId: string,
): Promise<Uint8Array> {
  if (xwingSeed.length !== 32) throw new Error("expected 32-byte xwingSeed");
  return hkdfSha256(
    xwingSeed,
    null,
    utf8Bytes(`dm-vk-journal-v1|${userId.trim().toLowerCase()}`),
    32,
  );
}

/** Journal words with the place they were sealed for. The place is inside the seal, so the server can
 *  neither read nor change it. `familyId` is null for an entry sealed before the place was written;
 *  `memberId` alone is null for one that an earlier version edited, whose seal names the family only. */
export type OpenedJournal = { text: string; familyId: string | null; memberId: string | null };

type JournalEntryKey = { vkJournal: Uint8Array; authorUserId: string; entryDateIso: string };

const journalDayAad = (version: "v4" | "v5", p: JournalEntryKey) =>
  `dossiermd/journal/${version}|user:${p.authorUserId.trim().toLowerCase()}|date:${p.entryDateIso.trim()}`;

const journalSubkey = (version: "v4" | "v5", vkJournal: Uint8Array, aad: Uint8Array) =>
  hkdfSha256(vkJournal, null, concatBytes(utf8Bytes(`dossiermd/envelope/${version}/journal|`), aad), 32);

const JOURNAL_PLACE = /^family:([^|\n]+)\|member:([^|\n]+)\n/;

/** The seal is bound to the author and the day only, so the words still open after an import or a
 *  move, which give the entry new ids. The family and the person whose journal it is are written
 *  before the words, so the app can tell where an entry was written.
 *  TWIN: Android/iOS `TnoCrypto`; server `envelope.py` `encrypt_journal_prose`. */
export async function encryptJournalProse(params: JournalEntryKey & {
  text: string;
  familyId: string;
  memberId: string;
  detNonce?: Uint8Array;
}): Promise<string> {
  if (params.vkJournal.length !== 32) throw new Error("vkJournal must be 32 bytes");
  const place = `family:${params.familyId.trim().toLowerCase()}|member:${params.memberId.trim().toLowerCase()}\n`;
  // The whole of it, so an id can't bring a place of its own.
  if (JOURNAL_PLACE.exec(place)?.[0] !== place) throw new Error("a journal entry needs its family and person");
  const aad = utf8Bytes(journalDayAad("v5", params));
  const subkey = await journalSubkey("v5", params.vkJournal, aad);
  const nonce = params.detNonce ?? crypto.getRandomValues(new Uint8Array(12));
  const ct = await aesGcmEncrypt(subkey, nonce, utf8Bytes(place + params.text), aad);
  return b64uEncode(concatBytes(new Uint8Array([SLOT_JOURNAL]), nonce, ct));
}

/** Opens every form: today's, then the two before it. `familyId` and `entryId` are only for an entry
 *  that an earlier version edited. */
export async function decryptJournalProse(params: JournalEntryKey & {
  encryptedTextB64: string;
  familyId?: string | null;
  entryId?: string | null;
}): Promise<OpenedJournal> {
  if (params.vkJournal.length !== 32) throw new Error("vkJournal must be 32 bytes");
  const raw = b64uDecode(params.encryptedTextB64);
  if (raw.length < 29 || raw[0] !== SLOT_JOURNAL) {
    throw new Error("invalid 0x04 journal ciphertext");
  }
  const open = async (version: "v4" | "v5", aadText: string) => {
    const aad = utf8Bytes(aadText);
    const subkey = await journalSubkey(version, params.vkJournal, aad);
    return bytesToUtf8(await aesGcmDecrypt(subkey, raw.subarray(1, 13), raw.subarray(13), aad));
  };
  const placed = await open("v5", journalDayAad("v5", params)).catch(() => null);
  if (placed !== null) {
    const place = JOURNAL_PLACE.exec(placed);
    if (!place) throw new Error("invalid journal place");
    return { text: placed.slice(place[0].length), familyId: place[1], memberId: place[2] };
  }
  const familyId = params.familyId?.trim().toLowerCase();
  const entryId = params.entryId?.trim().toLowerCase();
  if (familyId && entryId) {
    const text = await open("v4", `dm-journal-v3:v2:${familyId}:${entryId}`).catch(() => null);
    if (text !== null) return { text, familyId, memberId: null };
  }
  return { text: await open("v4", journalDayAad("v4", params)), familyId: null, memberId: null };
}
