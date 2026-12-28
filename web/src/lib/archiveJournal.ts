import { ArchiveRefused, openProtectedArchive } from "./archivePassphrase";
import { decryptClientJournalText, mustSealOwnJournal } from "./vaultCustody";

/**
 * The words of the signed-in person's own journal, put into an archive on this device before it is
 * saved, and taken out again before an import. The server builds the archive but only ever holds
 * those words sealed, so it can't add them and must not be sent them.
 * TWIN: Android `data/ArchiveJournal.kt`, iOS `Data/ArchiveJournal.swift`; the server half is the
 * `stored` members in `app/export/portable.py`. All read `tests/fixtures/archive_journal_v1.json`.
 */

/** How many of the person's own entries kept their words sealed; null when the file could not be
 *  changed, because it is too large (ZIP64) or from a server that writes it another way. */
export type UnopenedEntries = number | null;

export function journalWordsNote(unopened: UnopenedEntries): string | null {
  if (unopened === null) return "The words of your journal could not be added to this file.";
  if (unopened === 0) return null;
  return unopened === 1
    ? "The words of 1 journal entry could not be opened on this device, so they are not in this file."
    : `The words of ${unopened} journal entries could not be opened on this device, so they are not in this file.`;
}

/** The journal and cycle days the server had to leave out of an archive, because their stored entry
 *  is damaged: the count in its `X-Archive-Unreadable-Days` header. */
export function leftOutDaysNote(count: number | undefined): string | null {
  if (!count) return null;
  return count === 1
    ? "1 damaged journal or cycle day could not be opened, so it is not in this file. The README in the file says which day."
    : `${count} damaged journal or cycle days could not be opened, so they are not in this file. The README in the file lists them.`;
}

type Row = { id: string; entry_date: string; text: string; encrypted_text?: string | null; author_user_id?: string | null };
type Entry = { name: string; at: number; start: number; size: number; offset: number };

const JOURNAL_DATA = "data/journal_entries.json";
const JOURNAL_SHARD = /^viewer\/data\/journal_entries-\d+\.js$/;
const END = 22;
const ZIP64 = 0xffffffff;

/** Thrown for a ZIP this can't change; the caller saves the file as it came. */
class UnsupportedZip extends Error {}

const need = (ok: boolean) => {
  if (!ok) throw new UnsupportedZip();
};

const view = async (zip: Blob, start: number, end: number) => new DataView(await zip.slice(start, end).arrayBuffer());

/** Every member of the ZIP from its central directory, in file order. */
async function readDirectory(zip: Blob) {
  need(zip.size >= END);
  const end = await view(zip, zip.size - END, zip.size);
  const [count, size, offset] = [end.getUint16(10, true), end.getUint32(12, true), end.getUint32(16, true)];
  // The end record sits right behind the directory: no comment, and no ZIP64 records between them.
  need(end.getUint32(0, true) === 0x06054b50 && offset + size + END === zip.size && count !== 0xffff);
  const directory = await view(zip, offset, offset + size);
  const entries: Entry[] = [];
  for (let at = 0; at < size; ) {
    need(at + 46 <= size && directory.getUint32(at, true) === 0x02014b50);
    const nameLength = directory.getUint16(at + 28, true);
    const next = at + 46 + nameLength + directory.getUint16(at + 30, true) + directory.getUint16(at + 32, true);
    need(next <= size);
    const name = new TextDecoder().decode(new Uint8Array(directory.buffer, at + 46, nameLength));
    const local = directory.getUint32(at + 42, true);
    need(local < offset);
    entries.push({ name, at, start: 0, size: directory.getUint32(at + 24, true), offset: local });
    if (name === JOURNAL_DATA || JOURNAL_SHARD.test(name)) {
      // Stored, not encrypted, its sizes in the header.
      need(directory.getUint16(at + 8, true) === 0 && directory.getUint16(at + 10, true) === 0);
      const header = await view(zip, local, local + 30);
      need(header.byteLength === 30 && header.getUint32(0, true) === 0x04034b50);
      const entry = entries[entries.length - 1];
      entry.start = local + 30 + header.getUint16(26, true) + header.getUint16(28, true);
      need(entry.start + entry.size <= offset);
    }
    at = next;
  }
  need(entries.length === count);
  entries.sort((a, b) => a.offset - b.offset);
  return { entries, directory, end, offset };
}

function crc32(bytes: Uint8Array): number {
  let crc = 0xffffffff;
  for (const byte of bytes) {
    crc ^= byte;
    for (let bit = 0; bit < 8; bit++) crc = (crc >>> 1) ^ (crc & 1 ? 0xedb88320 : 0);
  }
  return (crc ^ 0xffffffff) >>> 0;
}

/** JSON in plain ASCII with no `<`, so a browser reads it the same inside a script file. */
const asciiJson = (value: unknown, indent?: number) =>
  JSON.stringify(value, null, indent).replace(/[<\u007f-\uffff]/g, (c) => `\\u${c.charCodeAt(0).toString(16).padStart(4, "0")}`);

const ownSealed = (row: Row, userId: string) =>
  !row.text && !!row.encrypted_text && row.author_user_id?.toLowerCase() === userId.toLowerCase();

/** The archive with the `text` of each journal row that `textOf` answers for changed to its answer,
 *  in `data/journal_entries.json` and the offline viewer's copy of it. */
async function rewriteJournal(zip: Blob, textOf: (row: Row) => Promise<string | null>): Promise<Blob> {
  const { entries, directory, end, offset } = await readDirectory(zip);
  const read = (entry: Entry) => zip.slice(entry.start, entry.start + entry.size).text();
  const data = entries.find((entry) => entry.name === JOURNAL_DATA);
  need(!!data);
  const rows = JSON.parse(await read(data as Entry)) as Row[];
  const texts = new Map<string, string>();
  for (const row of rows) {
    const text = await textOf(row);
    if (text !== null) texts.set(row.id, text);
  }
  if (texts.size === 0) return zip;
  const changed = (list: Row[]) => list.map((row) => (texts.has(row.id) ? { ...row, text: texts.get(row.id) } : row));

  const parts: BlobPart[] = [];
  let shift = 0;
  for (const [index, entry] of entries.entries()) {
    need(entry.offset + shift < ZIP64);
    directory.setUint32(entry.at + 42, entry.offset + shift, true);
    const next = entries[index + 1]?.offset ?? offset;
    if (!entry.start) {
      parts.push(zip.slice(entry.offset, next));
      continue;
    }
    need(entry.start + entry.size === next);
    let text = await read(entry);
    if (entry === data) text = asciiJson(changed(rows), 2);
    else {
      // `_statement` in app/export/viewer.py: a call around the JSON, with "<!--" escaped as
      // no JSON reader accepts.
      const from = text.indexOf('{"rows":');
      need(from > 0 && text.endsWith("]);"));
      const shard = JSON.parse(text.slice(from, -3).replaceAll("<\\!--", "<!--")) as { rows: Row[] };
      text = `${text.slice(0, from)}${asciiJson({ rows: changed(shard.rows) })}]);`;
    }
    const bytes = new TextEncoder().encode(text);
    const header = await view(zip, entry.offset, entry.start);
    const crc = crc32(bytes);
    for (const [target, at] of [[header, 14], [directory, entry.at + 16]] as const) {
      target.setUint32(at, crc, true);
      target.setUint32(at + 4, bytes.length, true);
      target.setUint32(at + 8, bytes.length, true);
    }
    parts.push(header, bytes);
    shift += bytes.length - entry.size;
  }
  need(offset + shift < ZIP64);
  end.setUint32(16, offset + shift, true);
  return new Blob([...parts, directory, end], { type: "application/zip" });
}

/** Whether this is a ZIP that can't be changed, not a fault to report. */
const unchangeable = (error: unknown) => {
  if (!(error instanceof UnsupportedZip || error instanceof SyntaxError)) throw error;
};

/** The archive with the person's own journal words in it. Other people's entries stay as they are. */
export async function addJournalWords(
  zip: Blob,
  familyId: string,
  userId: string,
): Promise<{ blob: Blob; unopened: UnopenedEntries }> {
  let unopened = 0;
  try {
    const blob = await rewriteJournal(zip, async (row) => {
      if (!ownSealed(row, userId)) return null;
      const text = await decryptClientJournalText(userId, row.entry_date, row.encrypted_text as string, { familyId, entryId: row.id });
      if (text === null) unopened++;
      return text;
    });
    return { blob, unopened };
  } catch (error) {
    unchangeable(error);
    // Without sealed words of their own there is nothing missing to tell the person about.
    return { blob: zip, unopened: (await mustSealOwnJournal(userId)) ? null : 0 };
  }
}

/** For an archive that another program zipped again: its words would reach the server. */
export const ARCHIVE_WORDS_STAY =
  "DossierMD can’t take the words of your journal out of this file before the upload, so nothing was imported. Import the archive exactly as you downloaded it.";

/** What an import sends: the plain archive without the words of sealed entries. The server keeps the
 *  sealed text and must not see the words, so a protected archive is opened here too, and someone
 *  whose journal is sealed can't send a file this can't change. */
export async function archiveForImport(file: Blob, userId: string, passphrase: string): Promise<Blob> {
  const zip = await openProtectedArchive(file, passphrase);
  try {
    return await rewriteJournal(zip, async (row) => (row.text && row.encrypted_text ? "" : null));
  } catch (error) {
    unchangeable(error);
    if (await mustSealOwnJournal(userId)) throw new ArchiveRefused(ARCHIVE_WORDS_STAY);
    return zip;
  }
}
