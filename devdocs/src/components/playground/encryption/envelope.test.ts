import { readFileSync, writeFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import {
  HEADER_LEN,
  NONCE_LEN,
  SLOT_PRIVATE,
  TAG_LEN,
  VECTOR_INPUTS as V,
  blobAad,
  buildVectors,
  decryptField,
  deriveSubkey,
  encryptField,
  envelopeHeader,
  fieldAad,
  fieldParts,
  flipByte,
  fromHex,
  partAt,
  BODY_COLUMN,
  recordContext,
  TITLE_COLUMN,
  toHex,
} from "./envelope";

const vectorsPath = fileURLToPath(new URL("./vectors.json", import.meta.url));
const ctx1 = recordContext(V.record1, TITLE_COLUMN);

describe("vectors.json", () => {
  // tests/test_devdocs_playground_envelope.py decrypts and re-derives these with the server's
  // Python code. This test keeps the file in step with envelope.ts.
  it("matches what envelope.ts produces", async () => {
    const fresh = `${JSON.stringify(await buildVectors(), null, 2)}\n`;
    if (process.env.UPDATE_VECTORS) writeFileSync(vectorsPath, fresh);
    expect(readFileSync(vectorsPath, "utf8")).toBe(fresh);
  });
});

describe("context strings", () => {
  it("match the server's", () => {
    expect(recordContext("r", "title_ciphertext")).toBe("record:r|title_ciphertext");
    expect(fieldAad("f", "record:r|title_ciphertext")).toBe("f|record:r|title_ciphertext");
    expect(toHex(envelopeHeader(SLOT_PRIVATE, 0x0102))).toBe("21020102");
    expect(new TextDecoder().decode(blobAad(envelopeHeader(1, 1), "f", "record:r|title_ciphertext").slice(HEADER_LEN))).toBe("|f|record:r|title_ciphertext");
  });
});

describe("hkdf", () => {
  // RFC 5869 test case 3: SHA-256, no salt, no info. Shows an empty salt is the RFC's
  // "not provided" (HashLen zero bytes), which is what Python's HKDF(salt=None) uses.
  it("treats an empty salt as no salt (RFC 5869 case 3)", async () => {
    const ikm = new Uint8Array(22).fill(0x0b);
    const base = await crypto.subtle.importKey("raw", ikm, "HKDF", false, ["deriveBits"]);
    const okm = await crypto.subtle.deriveBits({ name: "HKDF", hash: "SHA-256", salt: new Uint8Array(0), info: new Uint8Array(0) }, base, 42 * 8);
    expect(toHex(new Uint8Array(okm))).toBe(
      "8da4e775a563c18f715f802a063c5a31b8a11f5c5ee1879ec3454e5f3c738d2d9d201395faa4b61a96c8",
    );
  });

  it("derives a different subkey for each context and each label", async () => {
    const standard = envelopeHeader(1, 1);
    const subkeys = await Promise.all(
      [
        blobAad(standard, V.familyA, ctx1),
        blobAad(standard, V.familyA, recordContext(V.record2, TITLE_COLUMN)),
        blobAad(standard, V.familyB, ctx1),
        blobAad(envelopeHeader(2, 1), V.familyA, ctx1),
        blobAad(envelopeHeader(1, 2), V.familyA, ctx1),
      ].map((aad) => deriveSubkey(V.keysA.standard, aad)),
    );
    expect(subkeys[0]).toHaveLength(32);
    expect(new Set(subkeys.map(toHex)).size).toBe(subkeys.length);
  });
});

describe("field envelope", () => {
  it("is 0x21 || slot || epoch || nonce || ciphertext || tag", async () => {
    const blob = await encryptField(V.keysA, "abc", V.familyA, ctx1, { nonce: V.nonces.title });
    expect(toHex(blob.slice(0, HEADER_LEN))).toBe("21010001");
    expect(blob).toHaveLength(HEADER_LEN + NONCE_LEN + 3 + TAG_LEN);
    expect(fieldParts(blob).map((p) => [p.name, p.start, p.bytes.length])).toEqual([
      ["version", 0, 1],
      ["slot", 1, 1],
      ["epoch", 2, 2],
      ["nonce", 4, 12],
      ["ciphertext", 16, 3],
      ["tag", 19, 16],
    ]);
    expect(partAt(blob, 0)).toBe("version");
    expect(partAt(blob, 3)).toBe("epoch");
    expect(partAt(blob, 16)).toBe("ciphertext");
    expect(partAt(blob, blob.length - 1)).toBe("tag");
    expect(partAt(blob, blob.length)).toBeNull();
  });

  it("decrypts in place with the key its label names", async () => {
    const standard = await encryptField(V.keysA, V.title, V.familyA, ctx1);
    expect(await decryptField(V.keysA, standard, V.familyA, ctx1)).toEqual({ ok: true, plaintext: V.title, step: "opened", slot: 1 });
    const priv = await encryptField(V.keysA, V.title, V.familyA, ctx1, { slot: SLOT_PRIVATE });
    expect(await decryptField(V.keysA, priv, V.familyA, ctx1)).toEqual({ ok: true, plaintext: V.title, step: "opened", slot: 2 });
  });

  it("fails in another family, another record, another column, or with any byte changed", async () => {
    const blob = await encryptField(V.keysA, V.title, V.familyA, ctx1);
    expect((await decryptField(V.keysA, blob, V.familyA, recordContext(V.record1, BODY_COLUMN))).ok).toBe(false);
    expect((await decryptField(V.keysB, blob, V.familyB, ctx1)).ok).toBe(false);
    expect((await decryptField(V.keysA, blob, V.familyA, recordContext(V.record2, TITLE_COLUMN))).ok).toBe(false);
    for (let i = 0; i < blob.length; i++) {
      expect((await decryptField(V.keysA, flipByte(blob, i, 0x80), V.familyA, ctx1)).ok, `byte ${i}`).toBe(false);
    }
  });

  it("ends a failed read the way FamilyCipher.decrypt does", async () => {
    const blob = await encryptField(V.keysA, V.title, V.familyA, ctx1);
    const step = async (b: typeof blob) => (await decryptField(V.keysA, b, V.familyA, ctx1)).step;
    expect(await step(flipByte(blob, 20, 1))).toBe("tag-failed");
    expect(await step(flipByte(blob, 1, 3))).toBe("tag-failed"); // slot 1 -> 2
    expect(await step(flipByte(blob, 3, 3))).toBe("tag-failed"); // epoch 1 -> 2
    expect(await step(flipByte(flipByte(blob, 1, 3), 3, 3))).toBe("epoch-locked");
    expect(await step(flipByte(blob, 0, 0x23))).toBe("not-readable"); // version 0x21 -> 2
    expect(await step(flipByte(blob, 1, 2))).toBe("not-readable"); // no such slot
    expect(await step(blob.slice(0, 20))).toBe("not-readable");
  });

  it("reads hex back", () => {
    expect(toHex(fromHex("00 ff10"))).toBe("00ff10");
    expect(() => fromHex("0g")).toThrow();
  });
});
