import { describe, expect, it } from "vitest";
import fixture from "../../../tests/fixtures/key_commitments_v1.json";
import { commitPrivate, commitStandard } from "./keyCommitment";
import { bytesToHex, hexToBytes } from "./tnoCrypto";

// The same vectors the server (tests/test_key_commitment.py), Android (KeyCommitmentTest.kt) and
// iOS (KeyCommitmentTests.swift) check.
describe("key commitments", () => {
  it.each(fixture.vectors)("reproduces the shared vector at epoch $epoch", async (v) => {
    expect(bytesToHex(await commitStandard(hexToBytes(v.dk_standard), v.family_id, v.epoch))).toBe(v.kc_std);
    expect(bytesToHex(await commitPrivate(hexToBytes(v.dk_private), v.family_id, v.epoch))).toBe(v.kc_priv);
  });

  it("refuses a key that is not 32 bytes and an epoch outside 1 to 65535", async () => {
    const v = fixture.vectors[0];
    await expect(commitStandard(new Uint8Array(31), v.family_id, 1)).rejects.toThrow();
    await expect(commitStandard(hexToBytes(v.dk_standard), v.family_id, 0)).rejects.toThrow();
    await expect(commitStandard(hexToBytes(v.dk_standard), v.family_id, 65536)).rejects.toThrow();
  });
});
