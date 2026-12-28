import { readFileSync } from "node:fs";
import { join } from "node:path";
import { unzipSync, zipSync } from "fflate";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { ARCHIVE_WORDS_STAY, addJournalWords, archiveForImport, journalWordsNote } from "@/lib/archiveJournal";
import { protectArchive } from "@/lib/archivePassphrase";
import { clearVaultCustody, markDemoSession, markOpaqueSession, storeJournalKey } from "@/lib/vaultCustody";

const fixture = JSON.parse(readFileSync(join(process.cwd(), "../tests/fixtures/archive_journal_v1.json"), "utf8")) as {
  family_id: string;
  user_id: string;
  vk_journal: string;
  zip: string;
  words: Record<string, string>;
  unopened: number;
};
const zip = Buffer.from(fixture.zip, "base64");
const blob = (bytes: Uint8Array) => new Blob([new Uint8Array(bytes)], { type: "application/zip" });
const bytes = async (file: Blob) => new Uint8Array(await file.arrayBuffer());
const add = (file: Uint8Array) => addJournalWords(blob(file), fixture.family_id, fixture.user_id.toUpperCase());

type Row = { id: string; text: string; encrypted_text?: string };
const DATA = "data/journal_entries.json";
const SHARDS = ["viewer/data/journal_entries-000.js", "viewer/data/journal_entries-001.js"];
const text = (raw: Uint8Array) => new TextDecoder().decode(raw);
/** What the offline viewer gets: the shard run as the script it is. */
function delivered(script: string): Row[] {
  const scope: { __DMD_DELIVER__?: [string, number, { rows: Row[] }][] } = {};
  new Function("window", script)(scope);
  return (scope.__DMD_DELIVER__ ?? []).flatMap(([, , part]) => part.rows);
}

describe("addJournalWords", () => {
  beforeEach(() => storeJournalKey(fixture.user_id, Buffer.from(fixture.vk_journal, "base64"), { persistReload: false }));
  afterEach(() => clearVaultCustody());

  it("puts the author's own words, and nobody else's, in the data and the viewer's copy", async () => {
    const { blob: out, unopened } = await add(zip);
    expect(unopened).toBe(fixture.unopened);
    const [before, after] = [unzipSync(zip), unzipSync(await bytes(out))];
    expect(Object.keys(after)).toEqual(Object.keys(before));
    const old = JSON.parse(text(before[DATA])) as Row[];
    const expected = old.map((row) => ({ ...row, text: fixture.words[row.id] ?? row.text }));
    expect(JSON.parse(text(after[DATA]))).toEqual(expected);
    expect(SHARDS.flatMap((name) => delivered(text(after[name])))).toEqual(expected);
    for (const name of [DATA, ...SHARDS]) expect(text(after[name])).toMatch(/^[\n\x20-\x7e]*$/);
    for (const name of SHARDS) expect(text(after[name])).not.toContain("<");
    for (const name of Object.keys(before))
      if (name !== DATA && !SHARDS.includes(name)) expect(after[name]).toEqual(before[name]);
  });

  it.each(["", "correct horse"])("takes the words out again before an import, with passphrase %j", async (passphrase) => {
    const { blob: withWords } = await add(zip);
    const file = passphrase ? await protectArchive(withWords, passphrase) : withWords;
    const sent = unzipSync(await bytes(await archiveForImport(file, passphrase)));
    const before = unzipSync(zip);
    expect(JSON.parse(text(sent[DATA]))).toEqual(JSON.parse(text(before[DATA])));
    expect(SHARDS.flatMap((name) => delivered(text(sent[name])))).toEqual(SHARDS.flatMap((name) => delivered(text(before[name]))));
  });

  it("sends a file with no such words as it is", async () => {
    const file = blob(zip);
    expect(await archiveForImport(file, "")).toBe(file);
  });

  it("refuses a ZIP another program packed again, also without the journal key here", async () => {
    const again = blob(zipSync(unzipSync(zip)));
    await expect(archiveForImport(again, "")).rejects.toThrow(ARCHIVE_WORDS_STAY);
    clearVaultCustody();
    await expect(archiveForImport(again, "")).rejects.toThrow(ARCHIVE_WORDS_STAY);
  });

  it("leaves the archive as it came without the journal key, and says how much stayed sealed", async () => {
    clearVaultCustody();
    const source = blob(zip);
    expect(await addJournalWords(source, fixture.family_id, fixture.user_id)).toEqual({ blob: source, unopened: 3 });
  });

  it("changes nothing for someone with no sealed entries", async () => {
    const source = blob(zip);
    const other = "99999999-9999-4999-8999-999999999999";
    expect(await addJournalWords(source, fixture.family_id, other)).toEqual({ blob: source, unopened: 0 });
  });

  const patched = (change: (copy: Buffer) => void) => {
    const copy = Buffer.from(zip);
    change(copy);
    return copy;
  };
  const directory = zip.readUInt32LE(zip.length - 6);
  const journal = zip.indexOf(DATA, directory) - 46;
  it.each<[string, Uint8Array]>([
    ["not a ZIP", Buffer.from("file")],
    ["empty", Buffer.alloc(0)],
    ["cut short", zip.subarray(0, zip.length - 1)],
    ["with a comment", Buffer.concat([zip, Buffer.from("x")])],
    ["with more members than its end record can count", patched((z) => z.writeUInt16LE(0xffff, z.length - 12))],
    ["with a compressed journal", patched((z) => z.writeUInt16LE(8, journal + 10))],
    ["with a journal that runs past the directory", patched((z) => z.writeUInt32LE(0xffff, journal + 24))],
    ["with a member beyond the end", patched((z) => z.writeUInt32LE(0xffffffff, directory + 42))],
    ["whose journal is not JSON", patched((z) => z.write("x", z.indexOf("[\n")))],
  ])("saves a file it can't change as it came: %s", async (_name, file) => {
    const { blob: out, unopened } = await add(file);
    expect(unopened).toBeNull();
    expect(Buffer.from(await bytes(out)).equals(Buffer.from(file))).toBe(true);
  });
});

it("says nothing about a file it can't change in the demo, whose journal is not sealed", async () => {
  markDemoSession();
  const source = blob(Buffer.from("file"));
  expect(await addJournalWords(source, fixture.family_id, fixture.user_id)).toEqual({ blob: source, unopened: 0 });
  // Never for a login that signed in with its own keys, whatever mark the tab kept.
  markOpaqueSession(fixture.user_id);
  expect(await addJournalWords(source, fixture.family_id, fixture.user_id)).toEqual({ blob: source, unopened: null });
  await clearVaultCustody();
});

it("says plainly which words are not in the file", () => {
  expect(journalWordsNote(0)).toBeNull();
  expect(journalWordsNote(1)).toBe("The words of 1 journal entry could not be opened on this device, so they are not in this file.");
  expect(journalWordsNote(2)).toBe("The words of 2 journal entries could not be opened on this device, so they are not in this file.");
  expect(journalWordsNote(null)).toBe("The words of your journal could not be added to this file.");
});
