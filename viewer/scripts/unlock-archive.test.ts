import { createCipheriv, createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it, vi } from "vitest";
import { deriveKey, passphraseCandidates, unlockArchive } from "../unlock/unwrap";

const repo = join(process.cwd(), "..");
const fixture = JSON.parse(readFileSync(join(repo, "tests/fixtures/archive_unlock_v1.json"), "utf8")) as {
  salt: string;
  nonce_prefix: string;
  zip: string;
  archives: { name: string; typed: string; server_passphrase: string; wrapped: string }[];
  size_key: string;
  sizes: { plain_bytes: number; wrapped_sha256: string }[];
};
const HEADER = 28;
const MIB = 1024 * 1024;
const zip = Buffer.from(fixture.zip, "base64");
const bytes = async (blob: Blob) => Buffer.from(await blob.arrayBuffer());

describe("archives the server wrapped", () => {
  it.each(fixture.archives)("opens: $name", async ({ typed, wrapped }) => {
    const opened = await unlockArchive(new Blob([Buffer.from(wrapped, "base64")]), typed);
    expect((await bytes(opened)).equals(zip)).toBe(true);
  }, 60_000);

  it("refuses a wrong passphrase", async () => {
    const file = new Blob([Buffer.from(fixture.archives[0].wrapped, "base64")]);
    await expect(unlockArchive(file, "correct horse batter")).rejects.toMatchObject({ reason: "passphrase" });
  }, 60_000);

  it("tries what the person typed as the header would have carried it", () => {
    expect(passphraseCandidates("plain")).toEqual(["plain"]);
    expect(passphraseCandidates(" a b\t")).toEqual(["a b", " a b\t"]);
    // A no-break space is part of the passphrase: only spaces and tabs are dropped.
    expect(passphraseCandidates("\u00a0a")).toEqual(["\u00a0a", "\u00c2\u00a0a"]);
  });

  it.each([
    ["it's my dog", "it\u2019s my dog"],
    ["'one' (\"two\")", "\u2018one\u2019 (\u201ctwo\u201d)"],
    ["dog--cat", "dog\u2014cat"],
  ])("also tries %s as an iPhone may have rewritten it", (typed, rewritten) => {
    expect(passphraseCandidates(typed)).toEqual([typed, Buffer.from(rewritten, "utf8").toString("latin1")]);
  });
});

// Everything below runs on a pinned key: the passphrase step is covered above and is slow by design.
const rawKey = Buffer.from(fixture.size_key, "hex");
const pinnedKey: typeof deriveKey = () => crypto.subtle.importKey("raw", rawKey, "AES-GCM", false, ["decrypt"]);
const open = (file: Uint8Array<ArrayBuffer>) => unlockArchive(new Blob([file]), "passphrase", undefined, pinnedKey);

function plainOf(size: number) {
  return Buffer.from(Uint8Array.from({ length: size }, (_, i) => i % 251));
}

/** The writer in `archive_crypto.py`; the digests in the fixture hold it to the real one. */
function wrap(plain: Buffer): { header: Buffer<ArrayBuffer>; frames: Buffer<ArrayBuffer>[] } {
  const prefix = Buffer.from(fixture.nonce_prefix, "hex");
  const count = Math.max(1, Math.ceil(plain.length / MIB));
  const frames = Array.from({ length: count }, (_, index) => {
    const counter = Buffer.alloc(8);
    counter.writeBigUInt64BE(BigInt(index));
    const cipher = createCipheriv("aes-256-gcm", rawKey, Buffer.concat([prefix, counter]));
    cipher.setAAD(Buffer.concat([counter, Buffer.from([index === count - 1 ? 1 : 0])]));
    const sealed = [cipher.update(plain.subarray(index * MIB, (index + 1) * MIB)), cipher.final(), cipher.getAuthTag()];
    const length = Buffer.alloc(4);
    length.writeUInt32BE(sealed.reduce((sum, part) => sum + part.length, 0));
    return Buffer.concat([length, ...sealed]);
  });
  return { header: Buffer.concat([Buffer.from("DMARC1\0\0"), Buffer.from(fixture.salt, "hex"), prefix]), frames };
}

describe("frames", () => {
  it.each(fixture.sizes)("opens an archive of $plain_bytes bytes", async ({ plain_bytes, wrapped_sha256 }) => {
    const plain = plainOf(plain_bytes);
    const { header, frames } = wrap(plain);
    const file = Buffer.concat([header, ...frames]);
    expect(createHash("sha256").update(file).digest("hex")).toBe(wrapped_sha256);
    expect((await bytes(await open(file))).equals(plain)).toBe(true);
  });

  const { header, frames } = wrap(plainOf(2 * MIB + 10));
  const whole = Buffer.concat([header, ...frames]);
  const second = HEADER + frames[0].length;
  const third = second + frames[1].length;
  const flipped = (at: number) => {
    const copy = Buffer.from(whole);
    copy[at] ^= 1;
    return copy;
  };
  const single = wrap(plainOf(10));
  const singleFile = Buffer.concat([single.header, ...single.frames]);

  it.each<[string, Buffer<ArrayBuffer>]>([
    ["cut inside the header", whole.subarray(0, HEADER - 1)],
    ["cut after the header", whole.subarray(0, HEADER)],
    ["cut inside the first length", whole.subarray(0, HEADER + 3)],
    ["cut inside the first frame", whole.subarray(0, HEADER + 100)],
    ["cut after the first frame", whole.subarray(0, second)],
    ["cut inside a later length", whole.subarray(0, second + 2)],
    ["cut inside a later frame", whole.subarray(0, third - 1)],
    ["without its last frame", whole.subarray(0, third)],
    ["cut by one byte", whole.subarray(0, whole.length - 1)],
    ["one byte too long", Buffer.concat([whole, Buffer.from([0])])],
    ["one byte too long, one frame", Buffer.concat([singleFile, Buffer.from([0])])],
    ["followed by a whole frame", Buffer.concat([whole, frames[2]])],
    ["one frame, followed by another", Buffer.concat([singleFile, single.frames[0]])],
    ["with its later frames swapped", Buffer.concat([header, frames[0], frames[2], frames[1]])],
    ["with a frame repeated", Buffer.concat([header, frames[0], frames[0], frames[1], frames[2]])],
    ["with a frame left out", Buffer.concat([header, frames[0], frames[2]])],
    ["changed in the second frame", flipped(second + 4)],
    ["changed in a length", flipped(second + 3)],
    ["changed in the last tag", flipped(whole.length - 1)],
    ["with an oversized length", flipped(HEADER)],
  ])("refuses an archive %s", async (_name, file) => {
    await expect(open(file)).rejects.toMatchObject({ reason: "damaged" });
  });

  it.each<[string, number]>([
    ["nonce prefix", HEADER - 1],
    ["first frame", HEADER + 4],
  ])("cannot tell a changed %s from a wrong passphrase", async (_name, at) => {
    await expect(open(flipped(at))).rejects.toMatchObject({ reason: "passphrase" });
  });

  it("refuses any other file before the slow passphrase step", async () => {
    const derive = vi.fn(pinnedKey);
    for (const other of [zip, Buffer.alloc(0), Buffer.from("DMARC2\0\0".padEnd(100, "x"))]) {
      await expect(unlockArchive(new Blob([other]), "passphrase", undefined, derive)).rejects.toMatchObject({
        reason: "not-protected",
      });
    }
    expect(derive).not.toHaveBeenCalled();
  });
});

describe("the page the apps hand out", () => {
  const page = readFileSync(join(repo, "shared/dossiermd-unlock.html"), "utf8");

  it("allows only its own two inline parts", () => {
    const hash = (text: string) => `'sha256-${createHash("sha256").update(text).digest("base64")}'`;
    const part = (tag: string) => page.slice(page.indexOf(`<${tag}>`) + tag.length + 2, page.indexOf(`</${tag}>`));
    expect(page.match(/<(script|style)\b/g)).toHaveLength(2);
    expect(page).toContain(
      `content="default-src 'none'; script-src ${hash(part("script"))}; style-src ${hash(part("style"))}; ` +
        `base-uri 'none'; form-action 'none'"`,
    );
  });

  it("loads nothing and has no way to send anything", () => {
    const markup = page.slice(0, page.lastIndexOf("<!--"));
    expect(markup).not.toMatch(/https?:|\ssrc=|\shref=|url\(|@import/);
    expect(markup).not.toMatch(/\b(fetch|XMLHttpRequest|WebSocket|EventSource|sendBeacon|RTCPeerConnection|import)\s*\(/);
  });
});
