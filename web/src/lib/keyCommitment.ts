/**
 * Per-epoch key commitments for a `tno_v3` family. The device that makes a family's
 * keys sends both commitments with the sign-up request; the server then refuses any other key at
 * that epoch (403 `vault_keys_unrecognised`).
 *
 *   kc = HMAC-SHA256(HKDF-SHA256(key, salt = none, info = label, L = 32), familyId ‖ u16be(epoch))
 *
 * `familyId` is the 16 raw UUID bytes; the labels are `dm-kc-v1|std` and `dm-kc-v1|priv`.
 *
 * Twins, byte-identical: `app/security/key_commitment.py` ↔ Android `security/KeyCommitment.kt`
 * ↔ iOS `Security/KeyCommitment.swift`. All read `tests/fixtures/key_commitments_v1.json`.
 */
import { concatBytes, hkdfSha256, hmacSha256, utf8Bytes, uuidToBytes } from "./tnoCrypto";

async function commit(label: string, key: Uint8Array, familyId: string, epoch: number): Promise<Uint8Array> {
  if (key.length !== 32) throw new Error("a family key is 32 bytes");
  if (!Number.isInteger(epoch) || epoch < 1 || epoch > 0xffff) {
    throw new Error("key epoch must fit an unsigned 16-bit number, from 1");
  }
  const macKey = await hkdfSha256(key, null, utf8Bytes(label), 32);
  const epochBytes = new Uint8Array([epoch >> 8, epoch & 0xff]);
  try {
    return await hmacSha256(macKey, concatBytes(uuidToBytes(familyId), epochBytes));
  } finally {
    macKey.fill(0);
  }
}

/** The commitment to a family's standard-slot key at `epoch`. */
export function commitStandard(dkStandard: Uint8Array, familyId: string, epoch: number): Promise<Uint8Array> {
  return commit("dm-kc-v1|std", dkStandard, familyId, epoch);
}

/** The commitment to a family's private-slot key at `epoch`. */
export function commitPrivate(dkPrivate: Uint8Array, familyId: string, epoch: number): Promise<Uint8Array> {
  return commit("dm-kc-v1|priv", dkPrivate, familyId, epoch);
}
