import { argon2idAsync } from "@noble/hashes/argon2.js";
import { aesGcmEncrypt } from "./tnoCrypto";

/**
 * An archive passphrase: sent to the server for an import, and used on this device to protect a
 * download. TWIN: Android `data/ArchivePassphrase.kt`, iOS `Data/ArchivePassphrase.swift`; the
 * format belongs to `app/export/archive_crypto.py`. All read `tests/fixtures/archive_unlock_v1.json`.
 */

/** Exactly what was typed, as percent-encoded UTF-8: a header can't carry every character. */
export const archivePassphraseHeader = (typed: string) => encodeURIComponent(typed);

/** Counted as the server counts: code points, however an accented letter is composed. */
export const archivePassphraseTooShort = (typed: string) => typed !== "" && [...typed.normalize("NFKC")].length < 8;

/** What the server says of a passphrase it refuses; here before anything is downloaded. */
export const ARCHIVE_PASSPHRASE_REFUSED =
  "Use a passphrase of 8 to 256 characters, with no tabs, line breaks or unknown characters.";

/** Control, unassigned and broken characters could make another key on another device. */
export const archivePassphraseAccepted = (typed: string) =>
  [...typed].length <= 256 && [...canonicalPassphrase(typed)].length >= 8 && !/[\p{Cc}\p{Cn}\p{Cs}]/u.test(typed);

/** The form of a typed passphrase the key is made from: `canonical_passphrase` in the format's file,
 *  `canonicalPassphrase` in the unlock page. */
export const canonicalPassphrase = (typed: string) =>
  typed
    .normalize("NFKC")
    .replace(/[\u2018-\u201b]/g, "'")
    .replace(/[\u201c-\u201f\u00ab\u00bb]/g, '"')
    .replace(/[\u2013\u2014]/g, "--");

const FRAME = 1024 * 1024;

const archiveKey = (passphrase: string, salt: Uint8Array) =>
  argon2idAsync(new TextEncoder().encode(canonicalPassphrase(passphrase)), salt, { t: 3, m: 64 * 1024, p: 4, dkLen: 32 });

/** The protected form of a downloaded archive (`wrap_stream_prepared`), made on this device because
 *  the words of its owner's journal are in it and the server never sees them. */
export async function protectArchive(
  zip: Blob,
  passphrase: string,
  { random = (size: number) => crypto.getRandomValues(new Uint8Array(size)), derive = archiveKey } = {},
): Promise<Blob> {
  const salt = random(16);
  const prefix = random(4);
  const key = await derive(passphrase, salt);
  const parts: BlobPart[] = [new TextEncoder().encode("DMARC1\0\0"), salt as BlobPart, prefix as BlobPart];
  const last = Math.max(0, Math.ceil(zip.size / FRAME) - 1);
  for (let index = 0; index <= last; index++) {
    const nonce = new Uint8Array(12);
    nonce.set(prefix);
    new DataView(nonce.buffer).setBigUint64(4, BigInt(index));
    const additional = new Uint8Array(9);
    additional.set(nonce.subarray(4));
    additional[8] = index === last ? 1 : 0;
    const plain = new Uint8Array(await zip.slice(index * FRAME, (index + 1) * FRAME).arrayBuffer());
    const sealed = await aesGcmEncrypt(key, nonce, plain, additional);
    const length = new DataView(new ArrayBuffer(4));
    length.setUint32(0, sealed.length);
    // One Blob a frame, not one buffer: the browser can move a Blob out of the page's memory.
    parts.push(new Blob([length, sealed as BlobPart]));
  }
  key.fill(0);
  return new Blob(parts, { type: "application/octet-stream" });
}
