import { describe, expect, it, vi } from "vitest";
import { readFileSync } from "node:fs";
import goldens from "../../../tests/fixtures/file_safety/goldens.json";
import { classifyFile, isSafeFileId, newFileId, safeFileName, SIGNATURE_BYTES } from "./fileSafety";

const FILE_ID = "00000000-0000-0000-0000-000000000024";
export const FIXTURE_NOW_ISO = "2026-10-16T12:00:00Z";
export const ZIP_FIXTURE_TIMESTAMP = [2026, 10, 16, 12, 0, 0];
const hex = (s: string) => Uint8Array.from(s.match(/../g) ?? [], (b) => parseInt(b, 16));

describe("file safety twins (Python / Kotlin / Swift)", () => {
  it.each(goldens)("$id", (c) => {
    const result = classifyFile(c.filename, c.declared_type, hex(c.head_hex));
    expect([result.contentType, result.suffix, result.previewKind]).toEqual([
      c.expected_type, c.expected_suffix, c.expected_kind,
    ]);
    expect(safeFileName(FILE_ID, result)).toBe(`${FILE_ID}.${c.expected_suffix}`);
  });
  // Same vectors as Android FileSafetyTest.kt and iOS FileSafetyTests.swift.
  it("names a file only by a canonical UUID", () => {
    const safety = classifyFile("x.bin", null, new Uint8Array());
    expect(safeFileName("00000000-0000-0000-0000-00000000002A", safety)).toBe("00000000-0000-0000-0000-00000000002a.bin");
    for (const id of ["../../escape", "doc-1", "", "00000000-0000-0000-0000-000000000024/../x", "00000000000000000000000000000024", "{00000000-0000-0000-0000-000000000024}"]) {
      expect(() => safeFileName(id, safety), id).toThrow("safe_file_id");
    }
  });
  it("mints a v4 file id without crypto.randomUUID (absent on a plain-http self-host)", () => {
    const randomUUID = vi.spyOn(crypto, "randomUUID").mockImplementation(() => { throw new TypeError("insecure context"); });
    try {
      const id = newFileId();
      expect(id).toMatch(/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
      expect(isSafeFileId(id)).toBe(true);
      expect(newFileId()).not.toBe(id);
    } finally { randomUUID.mockRestore(); }
  });
  it("rejects overlong prefixes before classification", () => {
    expect(() => classifyFile("x.txt", "text/plain", new Uint8Array(SIGNATURE_BYTES + 1))).toThrow("file_signature_limit");
  });
  it("permits only a final incomplete UTF-8 sequence at the prefix boundary", () => {
    const bytes = new Uint8Array(SIGNATURE_BYTES).fill(65); bytes[SIGNATURE_BYTES - 1] = 0xe2;
    expect(classifyFile("x.txt", null, bytes).previewKind).toBe("text");
    expect(classifyFile("x.txt", null, bytes.slice(-2)).previewKind).toBe("unsupported");
    bytes[0] = 0xff;
    expect(classifyFile("x.txt", null, bytes).previewKind).toBe("unsupported");
  });
  it.each(["x.svg", "x.PDF.HTML. ", "x\\y.pdf", "x/ok.pdf", "x\u0000.pdf"])("refuses %s", (name) => {
    expect(classifyFile(name, "application/pdf", hex(goldens[5].head_hex)).suffix).toBe("bin");
  });
  it("pins native golden case IDs and complete expected names", () => {
    for (const path of ["../android/app/src/test/java/com/dossiermd/FileSafetyTest.kt", "../ios/DossierMDTests/FileSafetyTests.swift"]) {
      const source = readFileSync(path, "utf8");
      for (const c of goldens) {
        expect(source).toContain(`"${c.id}"`);
        expect(source).toContain(`"${FILE_ID}.${c.expected_suffix}"`);
      }
      expect(source).toContain(FIXTURE_NOW_ISO);
    }
  });
});
