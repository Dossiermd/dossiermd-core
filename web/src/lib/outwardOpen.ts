/**
 * Device-sealed outward sharing: the recipient's side (ADR-0061). Pure: opens a
 * fetched envelope in memory with the link key from the URL fragment and/or the password
 * layer's `pw_root`. Nothing here sends, stores or logs a key, a password or plaintext.
 */
import {
  FLAG_LINK_KEY,
  FLAG_PASSWORD,
  normPassword,
  openEnvelope,
  OutwardSealError,
  parseHeader,
  unframe,
  type FrameMeta,
  type OutwardPurpose,
} from "./outwardSeal";

/** The purposes a report link may carry: a doctor link, a scheduled run, an emergency copy. */
export const REPORT_LINK_PURPOSES: readonly OutwardPurpose[] = ["report", "schedule", "emergency"];
export const DOCUMENT_LINK_PURPOSES: readonly OutwardPurpose[] = ["document"];

/** The flags the public meta implies: a link key when `needs_link_key`, a password when it
 *  names a KDF. The envelope's header must say exactly this. */
export function expectedFlags(meta: { needs_link_key?: boolean | null; kdf?: unknown }): number {
  return (meta.needs_link_key ? FLAG_LINK_KEY : 0) | (meta.kdf ? FLAG_PASSWORD : 0);
}

/** A typed password that cannot be a share password (outside the alphabet) is refused here,
 *  before any key work or request: the page says the password didn't work. */
export function plausibleSharePassword(password: string): boolean {
  return normPassword(password) !== null;
}

/** Open a fetched copy: the header must carry an allowed purpose and exactly the flags the
 *  meta said, and the blob id the caller expects when it knows one; else it is refused
 *  without opening. */
export async function openSealedCopy(params: {
  envelope: Uint8Array;
  allowed: readonly OutwardPurpose[];
  flags: number;
  kLink?: Uint8Array | null;
  pwRoot?: Uint8Array | null;
  blobId?: string;
}): Promise<{ purpose: OutwardPurpose; meta: FrameMeta; body: Uint8Array }> {
  const head = parseHeader(params.envelope);
  if (!params.allowed.includes(head.purpose)) throw new OutwardSealError("purpose does not match");
  const plaintext = await openEnvelope(
    params.envelope,
    { kLink: params.kLink ?? null, pwRoot: params.pwRoot ?? null },
    { purpose: head.purpose, flags: params.flags, blobId: params.blobId },
  );
  const { meta, body } = unframe(plaintext);
  return { purpose: head.purpose, meta, body };
}
