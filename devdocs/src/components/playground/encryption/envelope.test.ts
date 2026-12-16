import { readFileSync, writeFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import {
  NONCE_LEN,
  TAG_LEN,
  VECTOR_INPUTS as V,
  buildVectors,
  decryptField,
  deriveSubkey,
  encryptField,
  fieldAad,
  fieldParts,
  flipByte,
  fromHex,
  hkdfInfo,
  kmsUnwrap,
  kmsWrap,
  partAt,
  BODY_COLUMN,
  recordContext,
  TITLE_COLUMN,
  toHex,
  wrapAad,
  wrapParts,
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
    expect(wrapAad("f")).toBe("family:f");
    expect(recordContext("r", "title_ciphertext")).toBe("record:r|title_ciphertext");
    expect(fieldAad("f", "record:r|title_ciphertext")).toBe("f|record:r|title_ciphertext");
    expect(hkdfInfo("f|record:r|title_ciphertext")).toBe("dossiermd/envelope/v2|f|record:r|title_ciphertext");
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

  it("derives a different subkey for each context", async () => {
    const one = await deriveSubkey(V.dekA, fieldAad(V.familyA, ctx1));
    const two = await deriveSubkey(V.dekA, fieldAad(V.familyA, recordContext(V.record2, TITLE_COLUMN)));
    const three = await deriveSubkey(V.dekA, fieldAad(V.familyB, ctx1));
    expect(one).toHaveLength(32);
    expect(toHex(one)).not.toBe(toHex(two));
    expect(toHex(one)).not.toBe(toHex(three));
  });
});

describe("key wrap", () => {
  it("is nonce || ciphertext || tag and round-trips", async () => {
    const wrapped = await kmsWrap(V.masterKey, V.dekA, V.familyA, V.nonces.wrapA);
    expect(wrapped).toHaveLength(NONCE_LEN + 32 + TAG_LEN);
    expect(toHex(wrapped.subarray(0, NONCE_LEN))).toBe(toHex(V.nonces.wrapA));
    expect(wrapParts(wrapped).map((p) => [p.name, p.bytes.length])).toEqual([
      ["nonce", 12],
      ["ciphertext", 32],
      ["tag", 16],
    ]);
    expect(toHex((await kmsUnwrap(V.masterKey, wrapped, V.familyA))!)).toBe(toHex(V.dekA));
  });

  it("refuses another family's id and another master key", async () => {
    const wrapped = await kmsWrap(V.masterKey, V.dekA, V.familyA);
    expect(await kmsUnwrap(V.masterKey, wrapped, V.familyB)).toBeNull();
    expect(await kmsUnwrap(V.newMasterKey, wrapped, V.familyA)).toBeNull();
  });
});

describe("field envelope", () => {
  it("is 0x02 || nonce || ciphertext || tag", async () => {
    const blob = await encryptField(V.dekA, "abc", V.familyA, ctx1, V.nonces.title);
    expect(blob[0]).toBe(2);
    expect(blob).toHaveLength(1 + NONCE_LEN + 3 + TAG_LEN);
    expect(fieldParts(blob).map((p) => [p.name, p.start, p.bytes.length])).toEqual([
      ["version", 0, 1],
      ["nonce", 1, 12],
      ["ciphertext", 13, 3],
      ["tag", 16, 16],
    ]);
    expect(partAt(blob, 0)).toBe("version");
    expect(partAt(blob, 13)).toBe("ciphertext");
    expect(partAt(blob, blob.length - 1)).toBe("tag");
    expect(partAt(blob, blob.length)).toBeNull();
  });

  it("decrypts in place on the version 2 path", async () => {
    const blob = await encryptField(V.dekA, V.title, V.familyA, ctx1);
    const r = await decryptField(V.dekA, blob, V.familyA, ctx1);
    expect(r).toEqual({ ok: true, plaintext: V.title, attempts: [{ framing: "v2", key: "subkey", ok: true }] });
  });

  it("fails in another family, another record, another column, or with any byte changed", async () => {
    const blob = await encryptField(V.dekA, V.title, V.familyA, ctx1);
    expect((await decryptField(V.dekA, blob, V.familyA, recordContext(V.record1, BODY_COLUMN))).ok).toBe(false);
    expect((await decryptField(V.dekB, blob, V.familyB, ctx1)).ok).toBe(false);
    expect((await decryptField(V.dekA, blob, V.familyA, recordContext(V.record2, TITLE_COLUMN))).ok).toBe(false);
    for (let i = 0; i < blob.length; i++) {
      expect((await decryptField(V.dekA, flipByte(blob, i, 0x80), V.familyA, ctx1)).ok, `byte ${i}`).toBe(false);
    }
  });

  it("tries the versioned framing, then the legacy one, as FamilyCipher.decrypt does", async () => {
    const blob = await encryptField(V.dekA, V.title, V.familyA, ctx1);
    const r = await decryptField(V.dekA, flipByte(blob, 20, 1), V.familyA, ctx1);
    expect(r.attempts).toEqual([
      { framing: "v2", key: "subkey", ok: false },
      { framing: "legacy", key: "dek", ok: false },
    ]);
    // Version byte 2 -> 1: the v1 path uses the DEK directly, a different key, so no downgrade.
    const v1 = await decryptField(V.dekA, flipByte(blob, 0, 3), V.familyA, ctx1);
    expect(v1.attempts.map((a) => a.framing)).toEqual(["v1", "legacy"]);
    expect(v1.ok).toBe(false);
    // An unknown version byte goes straight to the legacy framing.
    const unknown = await decryptField(V.dekA, flipByte(blob, 0, 1), V.familyA, ctx1);
    expect(unknown.attempts.map((a) => a.framing)).toEqual(["legacy"]);
  });

  it("does not bind the column: two fields of one record share a context", async () => {
    const body = await encryptField(V.dekA, V.body, V.familyA, ctx1);
    const asTitle = await decryptField(V.dekA, body, V.familyA, ctx1);
    expect(asTitle.ok && asTitle.plaintext).toBe(V.body);
  });

  it("reads hex back", () => {
    expect(toHex(fromHex("00 ff10"))).toBe("00ff10");
    expect(() => fromHex("0g")).toThrow();
  });
});
