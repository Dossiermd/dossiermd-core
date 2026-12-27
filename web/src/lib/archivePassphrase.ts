import { argon2idAsync } from "@noble/hashes/argon2.js";
import { aesGcmDecrypt, aesGcmEncrypt } from "./tnoCrypto";

/**
 * An archive passphrase: protects a download and opens it again for an import, both on this device.
 * TWIN: Android `data/ArchivePassphrase.kt`, iOS `Data/ArchivePassphrase.swift`; the
 * format belongs to `app/export/archive_crypto.py`. All read `tests/fixtures/archive_unlock_v1.json`.
 */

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

const MAGIC = new TextEncoder().encode("DMARC1\0\0");
const HEADER = 28;

/** A frame's nonce and additional data. */
function frameContext(prefix: Uint8Array, index: number, last: boolean): [Uint8Array, Uint8Array] {
  const nonce = new Uint8Array(12);
  nonce.set(prefix);
  new DataView(nonce.buffer).setBigUint64(4, BigInt(index));
  const additional = new Uint8Array(9);
  additional.set(nonce.subarray(4));
  additional[8] = last ? 1 : 0;
  return [nonce, additional];
}

/** The protected form of a downloaded archive (`wrap_stream_prepared`), made on this device because
 *  the words of its owner's journal are in it and the server never sees them. */
export async function protectArchive(
  zip: Blob,
  passphrase: string,
  { random = (size: number) => crypto.getRandomValues(new Uint8Array(size)), derive = archiveKey } = {},
): Promise<Blob> {
  needEncryption();
  const salt = random(16);
  const prefix = random(4);
  const key = await derive(passphrase, salt);
  const parts: BlobPart[] = [MAGIC, salt as BlobPart, prefix as BlobPart];
  const last = Math.max(0, Math.ceil(zip.size / FRAME) - 1);
  for (let index = 0; index <= last; index++) {
    const [nonce, additional] = frameContext(prefix, index, index === last);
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

/** Why an archive can't be used here, in words for the person. */
export class ArchiveRefused extends Error {}

/** Browsers offer encryption on https pages only (and on localhost). */
function needEncryption(): void {
  if (!crypto.subtle) throw new ArchiveRefused("An archive with a passphrase needs a secure (https) connection to DossierMD.");
}

/** The ZIP inside a protected archive; any other file as it is. Refuses in the
 *  words the import itself answers with. */
export async function openProtectedArchive(file: Blob, passphrase: string, derive = archiveKey): Promise<Blob> {
  const header = new Uint8Array(await file.slice(0, HEADER).arrayBuffer());
  if (!MAGIC.every((byte, at) => header[at] === byte)) return file;
  if (!passphrase) throw new Error("archive_passphrase_required");
  needEncryption();
  const key = await derive(passphrase, header.slice(8, 24));
  try {
    const parts: Blob[] = [];
    let at = HEADER;
    do {
      const size = new DataView(await file.slice(at, at + 4).arrayBuffer()).getUint32(0);
      const end = at + 4 + size;
      if (size > FRAME + 16 || end > file.size) throw new RangeError("frame");
      const sealed = new Uint8Array(await file.slice(at + 4, end).arrayBuffer());
      const [nonce, additional] = frameContext(header.slice(24), parts.length, end === file.size);
      parts.push(new Blob([(await aesGcmDecrypt(key, nonce, sealed, additional)) as BlobPart]));
      at = end;
    } while (at < file.size);
    return new Blob(parts, { type: "application/zip" });
  } catch (error) {
    // A tag that doesn't match, or a frame cut short. Anything else is not the passphrase's fault.
    if (error instanceof RangeError || (error as Error).name === "OperationError") throw new Error("archive_passphrase_incorrect");
    throw error;
  } finally {
    key.fill(0);
  }
}
