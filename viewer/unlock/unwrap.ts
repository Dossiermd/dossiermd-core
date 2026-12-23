import { argon2idAsync } from "@noble/hashes/argon2.js";

/**
 * Opens a passphrase-protected archive in the browser. TWIN of the reader in
 * `app/export/archive_crypto.py`, which owns the format:
 *
 *     "DMARC1\0\0" | salt (16) | nonce prefix (4) | [ length (4, big-endian) | ciphertext ]*
 *
 * Each frame is AES-256-GCM over at most 1 MiB; nonce = prefix | index (8), additional data =
 * index (8) | final (1). Both suites read `tests/fixtures/archive_unlock_v1.json`.
 */
const MAGIC = new TextEncoder().encode("DMARC1\0\0");
const HEADER = 28;
const TAG = 16;
const MAX_FRAME = 1024 * 1024 + TAG;

export type UnlockFailure = "not-protected" | "passphrase" | "damaged";

export class UnlockError extends Error {
  constructor(readonly reason: UnlockFailure) {
    super(reason);
  }
}

/** `deriving` runs 0 to 1 for each try of the passphrase, then `opening` for the file. */
export type Progress = (step: "deriving" | "opening", done: number) => void;

/**
 * The keys a typed passphrase can stand for. The apps send it as an HTTP header, which drops
 * outer spaces and tabs, and the server reads header bytes as Latin-1: a client that sent UTF-8
 * had its accented letters read as two characters each. An iPhone can also have changed straight
 * quotes and double hyphens to curly quotes and dashes as they were typed.
 */
export function passphraseCandidates(typed: string): string[] {
  const sent = typed.replace(/^[ \t]+|[ \t]+$/g, "");
  const misread = (text: string) => Array.from(new TextEncoder().encode(text), (byte) => String.fromCharCode(byte)).join("");
  const smart = sent
    .replace(/--/g, "\u2014")
    .replace(/(^|[\s([{])'/g, "$1\u2018")
    .replace(/(^|[\s([{])"/g, "$1\u201c")
    .replace(/'/g, "\u2019")
    .replace(/"/g, "\u201d");
  return [...new Set([sent, typed, misread(sent), misread(smart)])];
}

export async function deriveKey(passphrase: string, salt: Uint8Array, onProgress?: (done: number) => void): Promise<CryptoKey> {
  const raw = await argon2idAsync(new TextEncoder().encode(passphrase), salt, {
    t: 3,
    m: 64 * 1024,
    p: 4,
    dkLen: 32,
    onProgress,
  });
  const key = await crypto.subtle.importKey("raw", new Uint8Array(raw), "AES-GCM", false, ["decrypt"]);
  raw.fill(0);
  return key;
}

async function openFrame(key: CryptoKey, prefix: Uint8Array, index: number, final: boolean, frame: ArrayBuffer) {
  const iv = new Uint8Array(12);
  iv.set(prefix);
  new DataView(iv.buffer).setBigUint64(4, BigInt(index));
  const additionalData = new Uint8Array(9);
  additionalData.set(iv.subarray(4));
  additionalData[8] = final ? 1 : 0;
  try {
    return await crypto.subtle.decrypt({ name: "AES-GCM", iv, additionalData }, key, frame);
  } catch {
    return null;
  }
}

/** The frame at `offset`, its bounds checked before a byte of it is read. The last frame is the
 *  one that ends the file, and only the writer's last frame authenticates as such. */
async function readFrame(file: Blob, offset: number) {
  const length = new DataView(await file.slice(offset, offset + 4).arrayBuffer());
  if (length.byteLength !== 4) throw new UnlockError("damaged");
  const size = length.getUint32(0);
  const end = offset + 4 + size;
  if (size < TAG || size > MAX_FRAME || end > file.size) throw new UnlockError("damaged");
  return { bytes: await file.slice(offset + 4, end).arrayBuffer(), end, final: end === file.size };
}

/** The original ZIP, or an {@link UnlockError}. Never returns part of a file. */
export async function unlockArchive(
  file: Blob,
  passphrase: string,
  onProgress: Progress = () => {},
  derive: typeof deriveKey = deriveKey,
): Promise<Blob> {
  const header = new Uint8Array(await file.slice(0, HEADER).arrayBuffer());
  if (!MAGIC.every((byte, i) => header[i] === byte)) throw new UnlockError("not-protected");
  if (header.length !== HEADER) throw new UnlockError("damaged");
  const salt = header.slice(8, 24);
  const prefix = header.slice(24);

  let frame = await readFrame(file, HEADER);
  let key: CryptoKey | null = null;
  let plain: ArrayBuffer | null = null;
  for (const candidate of passphraseCandidates(passphrase)) {
    key = await derive(candidate, salt, (done) => onProgress("deriving", done));
    plain = await openFrame(key, prefix, 0, frame.final, frame.bytes);
    if (plain) break;
    // The key fits, but the file ends too early or too late.
    if (await openFrame(key, prefix, 0, !frame.final, frame.bytes)) throw new UnlockError("damaged");
  }
  if (!key || !plain) throw new UnlockError("passphrase");

  // One Blob a frame, not one buffer: the browser can move a Blob out of the page's memory.
  const parts = [new Blob([plain])];
  for (let index = 1; !frame.final; index++) {
    onProgress("opening", frame.end / file.size);
    frame = await readFrame(file, frame.end);
    plain = await openFrame(key, prefix, index, frame.final, frame.bytes);
    if (!plain) throw new UnlockError("damaged");
    parts.push(new Blob([plain]));
  }
  return new Blob(parts, { type: "application/zip" });
}
