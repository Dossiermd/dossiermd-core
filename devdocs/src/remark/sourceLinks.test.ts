import { describe, expect, it } from "vitest";
import { findSymbol } from "../../scripts/source-symbols.mjs";
import { sourceUrl } from "./sourceLinks.mjs";

const BLOB = "https://github.com/Dossiermd/dossiermd-core/blob/main/";

describe("gh: links", () => {
  it.each([
    ["app/security/boundary.py", "open_family_cipher", "async def open_family_cipher("],
    ["app/security/envelope.py", "FamilyCipher.encrypt", "def encrypt("],
    ["app/config.py", "Settings.ai_external_enabled", "ai_external_enabled: bool"],
    ["web/src/lib/rollup.ts", "RAW_MAX_DAYS", "RAW_MAX_DAYS = "],
    ["android/app/src/main/java/com/dossiermd/data/AppLock.kt", "sealV2", "fun sealV2("],
    ["ios/DossierMD/Data/AppLock.swift", "AppLock", "enum AppLock"],
  ])("finds %s#%s on the line that defines it", (path, symbol, code) => {
    const { line, text } = findSymbol(path, symbol);
    expect(text.split("\n")[0]).toContain(code);
    expect(sourceUrl(`gh:${path}#${symbol}`)).toBe(`${BLOB}${path}#L${line}`);
  });

  it.each([
    ["no_such_function", "no such definition"],
    ["encrypt", "definitions"], // two classes define it
    ["L40", "no such definition"], // a line number is not a definition
    ["L40-L58", "not a name"],
  ])("refuses #%s", (symbol, why) => {
    expect(() => sourceUrl(`gh:app/security/envelope.py#${symbol}`)).toThrow(why);
  });

  it("takes a module's own function over a method of the same name", () => {
    const { text } = findSymbol("app/security/worker_ticket.py", "ensure_synced");
    expect(text).toMatch(/^(async )?def ensure_synced\(/);
  });

  it("points at one place inside a long function", () => {
    const path = "app/export/portable.py";
    const line = Number(sourceUrl(`gh:${path}#_collect:meal-photos/`).split("#L")[1]);
    const { line: start, end } = findSymbol(path, "_collect");
    expect(line).toBeGreaterThan(start);
    expect(line).toBeLessThanOrEqual(end);
    expect(() => sourceUrl(`gh:${path}#_collect:no-such-code`)).toThrow("0 times, expected once");
    expect(() => sourceUrl(`gh:${path}#_collect:member_id`)).toThrow("expected once");
  });

  it("leaves a file or directory link without an anchor alone", () => {
    expect(sourceUrl("gh:SECURITY.md")).toBe(`${BLOB}SECURITY.md`);
    expect(sourceUrl("gh:app/rag/")).toBe("https://github.com/Dossiermd/dossiermd-core/tree/main/app/rag/");
  });
});
