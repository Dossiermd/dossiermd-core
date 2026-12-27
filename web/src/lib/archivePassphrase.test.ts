import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import {
  archivePassphraseAccepted,
  archivePassphraseHeader,
  archivePassphraseTooShort,
  canonicalPassphrase,
  protectArchive,
} from "@/lib/archivePassphrase";

const fixture = JSON.parse(readFileSync(join(process.cwd(), "../tests/fixtures/archive_unlock_v1.json"), "utf8")) as {
  salt: string;
  nonce_prefix: string;
  zip: string;
  size_key: string;
  sizes: { plain_bytes: number; wrapped_sha256: string }[];
  archives: { name: string; typed: string; header: string; key_text: string; wrapped: string }[];
  too_short: string[];
  long_enough: string[];
};

describe("archive passphrase", () => {
  it.each(fixture.archives)("sends as a header value: $name", ({ typed, header }) => {
    const sent = new Headers({ "X-Archive-Passphrase": archivePassphraseHeader(typed) }).get("X-Archive-Passphrase");
    expect(sent).toBe(header.replace(/%(21|27|28|29|2A)/g, (escape) => decodeURIComponent(escape)));
  });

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
