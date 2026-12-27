import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it, vi } from "vitest";
import {
  archivePassphraseAccepted,
  archivePassphraseTooShort,
  canonicalPassphrase,
  ArchiveRefused,
  openProtectedArchive,
  protectArchive,
} from "@/lib/archivePassphrase";

const fixture = JSON.parse(readFileSync(join(process.cwd(), "../tests/fixtures/archive_unlock_v1.json"), "utf8")) as {
  salt: string;
  nonce_prefix: string;
  zip: string;
  size_key: string;
  sizes: { plain_bytes: number; wrapped_sha256: string }[];
  archives: { name: string; typed: string; key_text: string; wrapped: string }[];
  too_short: string[];
  long_enough: string[];
};

describe("archive passphrase", () => {
  it("counts characters as the server does", () => {
    expect(fixture.too_short.filter((typed) => !archivePassphraseTooShort(typed))).toEqual([]);
    expect(["", ...fixture.long_enough].filter(archivePassphraseTooShort)).toEqual([]);
  });

  it.each(fixture.archives)("accepts and reads as the server does: $name", ({ typed, key_text }) => {
    expect(archivePassphraseAccepted(typed)).toBe(true);
    expect(canonicalPassphrase(typed)).toBe(key_text);
  });

  it("refuses what the server refuses", () => {
    expect([...fixture.long_enough, "\u{1f600}".repeat(256)].filter((typed) => !archivePassphraseAccepted(typed))).toEqual([]);
    const refused = [...fixture.too_short, "\u{1f600}".repeat(257), "abcd\0efgh", "abcd\tefgh", "abcd\nefgh", "abcdefgh\u0378", "abcdefgh\ud800"];
    expect(refused.filter(archivePassphraseAccepted)).toEqual([]);
  });
});

describe("protectArchive", () => {
  const random = (size: number) => new Uint8Array(Buffer.from(size === 16 ? fixture.salt : fixture.nonce_prefix, "hex"));
  const bytes = async (file: Blob) => Buffer.from(await file.arrayBuffer());

  it("makes the file the unlock page opens", async () => {
    const [{ typed, wrapped }] = fixture.archives;
    const out = await protectArchive(new Blob([Buffer.from(fixture.zip, "base64")]), typed, { random });
    expect((await bytes(out)).toString("base64")).toBe(wrapped);
  });

  it.each(fixture.sizes)("frames $plain_bytes bytes as the server does", async ({ plain_bytes, wrapped_sha256 }) => {
    const plain = Uint8Array.from({ length: plain_bytes }, (_, i) => i % 251);
    const derive = async () => new Uint8Array(Buffer.from(fixture.size_key, "hex"));
    const out = await protectArchive(new Blob([plain]), "", { random, derive });
    expect(createHash("sha256").update(await bytes(out)).digest("hex")).toBe(wrapped_sha256);
  });
});

describe("openProtectedArchive", () => {
  const file = (base64: string) => new Blob([Buffer.from(base64, "base64")]);
  const bytes = async (blob: Blob) => Buffer.from(await blob.arrayBuffer());
  const [{ typed, wrapped }] = fixture.archives;

  it("opens what the server made, and leaves a plain ZIP alone", async () => {
    expect((await bytes(await openProtectedArchive(file(wrapped), typed))).toString("base64")).toBe(fixture.zip);
    const plain = file(fixture.zip);
    expect(await openProtectedArchive(plain, "")).toBe(plain);
  });

  it("asks for a missing passphrase and refuses a wrong one", async () => {
    await expect(openProtectedArchive(file(wrapped), "")).rejects.toThrow("archive_passphrase_required");
    await expect(openProtectedArchive(file(wrapped), "not this one")).rejects.toThrow("archive_passphrase_incorrect");
  });

  // One each: every try stretches the passphrase, which takes seconds on a busy machine.
  it.each([
    ["cut after the header", (whole: Buffer) => whole.subarray(0, 28)],
    ["cut by one byte", (whole: Buffer) => whole.subarray(0, -1)],
    ["with a byte added", (whole: Buffer) => Buffer.concat([whole, Buffer.from("x")])],
  ])("refuses a file %s", async (_name, change) => {
    const changed = new Uint8Array(change(Buffer.from(wrapped, "base64")));
    await expect(openProtectedArchive(new Blob([changed]), typed)).rejects.toThrow("archive_passphrase_incorrect");
  });

  it("doesn't blame the passphrase on a page without encryption", async () => {
    const subtle = vi.spyOn(crypto, "subtle", "get").mockReturnValue(undefined as never);
    await expect(openProtectedArchive(file(wrapped), typed)).rejects.toThrow(ArchiveRefused);
    await expect(protectArchive(file(fixture.zip), typed)).rejects.toThrow(ArchiveRefused);
    subtle.mockRestore();
  });

  it("doesn't blame the passphrase for a file that can't be read", async () => {
    const unread = file(wrapped);
    const slice = unread.slice.bind(unread);
    vi.spyOn(unread, "slice").mockImplementation((from, to) => {
      if (from) throw new DOMException("gone", "NotReadableError");
      return slice(from, to);
    });
    await expect(openProtectedArchive(unread, typed)).rejects.toThrow("gone");
  });

  it.each(fixture.sizes)("opens every frame of $plain_bytes bytes", async ({ plain_bytes }) => {
    const plain = Buffer.from(Uint8Array.from({ length: plain_bytes }, (_, i) => i % 251));
    const derive = async () => new Uint8Array(Buffer.from(fixture.size_key, "hex"));
    const opened = await openProtectedArchive(await protectArchive(new Blob([plain]), "", { derive }), "any", derive);
    expect((await bytes(opened)).equals(plain)).toBe(true);
  });
});
