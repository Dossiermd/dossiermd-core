/**
 * The lab's state and its experiments. Each experiment states what it does, the question the
 * reader predicts, and the answer the server's code gives; experiments.test.ts runs every one
 * and checks the answer is what actually happens.
 */
import {
  type Attempt,
  type Bytes,
  KEY_LEN,
  decryptField,
  encryptField,
  equalBytes,
  fieldAad,
  flipByte,
  kmsUnwrap,
  kmsWrap,
  partAt,
  randomBytes,
  BODY_COLUMN,
  recordContext,
  TITLE_COLUMN,
  reencryptField,
  toHex,
} from "./envelope";

export type FamilyLabel = "A" | "B";
export type FieldName = "title" | "body";

export type FamilyState = { label: FamilyLabel; id: string; dek: Bytes; wrapped: Bytes; keyVersion: number };
export type RecordState = { id: string; plaintext: Record<FieldName, string>; blobs: Record<FieldName, Bytes> };

export type LabState = {
  master: { key: Bytes; generation: number } | null;
  families: FamilyState[];
  /** The record whose fields the lab encrypts. It belongs to Family A. */
  record: RecordState | null;
  /** A second record in Family A, used as the destination of a move. */
  otherRecordId: string;
};

export function emptyState(newId: () => string = () => crypto.randomUUID()): LabState {
  return { master: null, families: [], record: null, otherRecordId: newId() };
}

export function family(state: LabState, label: FamilyLabel): FamilyState {
  const f = state.families.find((x) => x.label === label);
  if (!f) throw new Error(`Family ${label} has not been created`);
  return f;
}

export function isReady(state: LabState): boolean {
  return Boolean(state.master && state.families.length === 2 && state.record);
}

// --- Set-up steps -------------------------------------------------------------------------

export function generateMaster(state: LabState): LabState {
  return { ...state, master: { key: randomBytes(KEY_LEN), generation: 1 } };
}

export async function createFamilies(state: LabState, newId: () => string = () => crypto.randomUUID()): Promise<LabState> {
  if (!state.master) throw new Error("Generate the master key first");
  const families: FamilyState[] = [];
  for (const label of ["A", "B"] as const) {
    const id = newId();
    const dek = randomBytes(KEY_LEN);
    families.push({ label, id, dek, wrapped: await kmsWrap(state.master.key, dek, id), keyVersion: 1 });
  }
  return { ...state, families, record: null };
}

export async function encryptRecord(state: LabState, plaintext: Record<FieldName, string>, newId: () => string = () => crypto.randomUUID()): Promise<LabState> {
  const a = family(state, "A");
  const id = state.record?.id ?? newId();
  const blobs = {
    title: await encryptField(a.dek, plaintext.title, a.id, recordContext(id, TITLE_COLUMN)),
    body: await encryptField(a.dek, plaintext.body, a.id, recordContext(id, BODY_COLUMN)),
  };
  return { ...state, record: { id, plaintext: { ...plaintext }, blobs } };
}

// --- Experiments --------------------------------------------------------------------------

export type ReadOutcome = "decrypts" | "fails";
export type StoreOutcome = "unchanged" | "reencrypted";
export type Outcome = ReadOutcome | StoreOutcome;

export type ExperimentId = "in-place" | "other-family" | "other-record" | "flip" | "swap" | "rotate-master" | "rotate-dek";

export type ExperimentDef = {
  id: ExperimentId;
  title: string;
  does: string;
  question: string;
  options: readonly { value: Outcome; label: string }[];
  expected: Outcome;
  /** True when the experiment replaces keys or ciphertext in the lab. */
  changesState: boolean;
};

const READ_OPTIONS = [
  { value: "decrypts", label: "Decrypts" },
  { value: "fails", label: "Fails" },
] as const;
const STORE_OPTIONS = [
  { value: "unchanged", label: "Stays the same" },
  { value: "reencrypted", label: "Is re-encrypted" },
] as const;

export const OUTCOME_WORD: Record<Outcome, string> = {
  decrypts: "Decrypts",
  fails: "Fails",
  unchanged: "Stays the same",
  reencrypted: "Is re-encrypted",
};

export const EXPERIMENTS: readonly ExperimentDef[] = [
  {
    id: "in-place",
    title: "Read it back where it was written",
    does: "Decrypt the title with Family A's data key and the record's own context.",
    question: "the title…",
    options: READ_OPTIONS,
    expected: "decrypts",
    changesState: false,
  },
  {
    id: "other-family",
    title: "Move it to another family",
    does: "Copy the title ciphertext into Family B, under the same record id, and read it there as Family B would.",
    question: "in Family B, the title…",
    options: READ_OPTIONS,
    expected: "fails",
    changesState: false,
  },
  {
    id: "other-record",
    title: "Move it to another record",
    does: "Copy the title ciphertext to a second record in Family A and read it there.",
    question: "on the other record, the title…",
    options: READ_OPTIONS,
    expected: "fails",
    changesState: false,
  },
  {
    id: "flip",
    title: "Change one byte",
    does: "XOR one stored byte with a mask, then read the title in place.",
    question: "with one byte changed, the title…",
    options: READ_OPTIONS,
    expected: "fails",
    changesState: false,
  },
  {
    id: "swap",
    title: "Swap two fields of one record",
    does: "Put the notes ciphertext in the title column of the same record and read the title.",
    question: "the title column…",
    options: READ_OPTIONS,
    expected: "fails",
    changesState: false,
  },
  {
    id: "rotate-master",
    title: "Rotate the master key",
    does: "Make a new master key. Unwrap each family's data key with the old one and wrap it again with the new one.",
    question: "the stored field ciphertext…",
    options: STORE_OPTIONS,
    expected: "unchanged",
    changesState: true,
  },
  {
    id: "rotate-dek",
    title: "Rotate Family A's data key",
    does: "Make a new data key for Family A, re-encrypt the record's fields under it and wrap it with the master key.",
    question: "the stored field ciphertext…",
    options: STORE_OPTIONS,
    expected: "reencrypted",
    changesState: true,
  },
];

export type Tone = "ok" | "fail" | "info";
export type Check = { label: string; tone: Tone; word: string };
export type ByteShow = { label: string; bytes: Uint8Array; layout: "field" | "wrap" | "key"; highlight?: number };

export type ExperimentResult = {
  outcome: Outcome;
  /** One plain sentence: what happened and why. */
  summary: string;
  /** The read path as FamilyCipher.decrypt runs it, when the experiment reads a field. */
  trace?: { aad: string; attempts: Attempt[]; plaintext?: string };
  /** Further facts, each a statement with its own verdict. */
  checks: Check[];
  bytes: ByteShow[];
  /** The lab's state after the experiment, when it changes keys or ciphertext. */
  state?: LabState;
};

export type FlipOptions = { index: number; mask: number };

function readCheck(label: string, ok: boolean): Check {
  return { label, tone: ok ? "ok" : "fail", word: ok ? "Decrypts" : "Fails" };
}

async function read(dek: Bytes, blob: Bytes, familyId: string, recordId: string, column: string = TITLE_COLUMN) {
  const ctx = recordContext(recordId, column);
  const r = await decryptField(dek, blob, familyId, ctx);
  return { aad: fieldAad(familyId, ctx), attempts: r.attempts, plaintext: r.ok ? r.plaintext : undefined, ok: r.ok };
}

export async function runExperiment(
  id: ExperimentId,
  state: LabState,
  flip: FlipOptions = { index: 13, mask: 1 },
): Promise<ExperimentResult> {
  if (!isReady(state) || !state.master || !state.record) throw new Error("Finish the set-up steps first");
  const a = family(state, "A");
  const b = family(state, "B");
  const rec = state.record;
  const title = rec.blobs.title;

  switch (id) {
    case "in-place": {
      const r = await read(a.dek, title, a.id, rec.id);
      return {
        outcome: r.ok ? "decrypts" : "fails",
        summary: "Same key, same context: the subkey is the one the writer derived and the associated data matches, so the tag verifies.",
        trace: r,
        checks: [],
        bytes: [{ label: "Title ciphertext", bytes: title, layout: "field" }],
      };
    }
    case "other-family": {
      const r = await read(b.dek, title, b.id, rec.id);
      const keyOnly = await read(b.dek, title, a.id, rec.id);
      const contextOnly = await read(a.dek, title, b.id, rec.id);
      return {
        outcome: r.ok ? "decrypts" : "fails",
        summary:
          "Family B reads with its own data key and its own family id in the context. Either difference alone is enough: the probes below change one at a time.",
        trace: r,
        checks: [
          readCheck("Probe: Family B's key, Family A's context", keyOnly.ok),
          readCheck("Probe: Family A's key, Family B's context", contextOnly.ok),
        ],
        bytes: [{ label: "Title ciphertext, unchanged, now in Family B", bytes: title, layout: "field" }],
      };
    }
    case "other-record": {
      const r = await read(a.dek, title, a.id, state.otherRecordId);
      return {
        outcome: r.ok ? "decrypts" : "fails",
        summary:
          "The key is right but the context names a different record, so the derived subkey differs and the associated data does not match.",
        trace: r,
        checks: [],
        bytes: [{ label: "Title ciphertext, unchanged, now on the other record", bytes: title, layout: "field" }],
      };
    }
    case "flip": {
      const index = Math.min(Math.max(0, Math.trunc(flip.index)), title.length - 1);
      const mask = flip.mask & 0xff || 1;
      const changed = flipByte(title, index, mask);
      const r = await read(a.dek, changed, a.id, rec.id);
      const part = partAt(title, index);
      return {
        outcome: r.ok ? "decrypts" : "fails",
        summary:
          `Byte ${index} (${part}) went from ${toHex(title.subarray(index, index + 1))} to ${toHex(changed.subarray(index, index + 1))}. ` +
          (part === "version"
            ? "The version byte is not encrypted, but it chooses the framing and the key. The reader tries that choice, then the legacy framing, and neither authenticates."
            : "The GCM tag covers the ciphertext and depends on the nonce, so the tag check fails."),
        trace: r,
        checks: [],
        bytes: [{ label: "Title ciphertext with one byte changed", bytes: changed, layout: "field", highlight: index }],
      };
    }
    case "swap": {
      const r = await read(a.dek, rec.blobs.body, a.id, rec.id);
      return {
        outcome: r.ok ? "decrypts" : "fails",
        summary:
          "Each field is sealed under its own context, record:<id>|<column>. The notes were sealed for the body column, so reading them as the title fails the tag check.",
        trace: r,
        checks: [],
        bytes: [{ label: "Notes ciphertext, now in the title column", bytes: rec.blobs.body, layout: "field" }],
      };
    }
    case "rotate-master": {
      const oldKey = state.master.key;
      const newKey = randomBytes(KEY_LEN);
      const families: FamilyState[] = [];
      for (const f of state.families) {
        const dek = await kmsUnwrap(oldKey, f.wrapped, f.id);
        if (!dek) throw new Error(`Family ${f.label}'s data key did not unwrap`);
        families.push({ ...f, wrapped: await kmsWrap(newKey, dek, f.id) });
      }
      const next: LabState = { ...state, master: { key: newKey, generation: state.master.generation + 1 }, families };
      const na = family(next, "A");
      const unwrapped = await kmsUnwrap(newKey, na.wrapped, na.id);
      const oldOpensNew = await kmsUnwrap(oldKey, na.wrapped, na.id);
      const still = await read(unwrapped ?? na.dek, title, na.id, rec.id);
      const sameBlobs = equalBytes(next.record!.blobs.title, title) && equalBytes(next.record!.blobs.body, rec.blobs.body);
      return {
        outcome: sameBlobs ? "unchanged" : "reencrypted",
        summary:
          "In the lab, only the two 60-byte wrapped data keys were rewritten. The data keys themselves did not change, so no field was touched.",
        trace: still,
        checks: [
          { label: "Family A's data key, unwrapped with the new master key, is the same 32 bytes", tone: unwrapped && equalBytes(unwrapped, a.dek) ? "ok" : "fail", word: unwrapped && equalBytes(unwrapped, a.dek) ? "Same" : "Different" },
          { label: "The old master key opens the new wrap", tone: oldOpensNew ? "ok" : "fail", word: oldOpensNew ? "Opens" : "Fails" },
          { label: "Title and notes ciphertext, byte for byte", tone: "info", word: sameBlobs ? "Identical" : "Changed" },
        ],
        bytes: [
          { label: "Family A wrapped data key, before", bytes: a.wrapped, layout: "wrap" },
          { label: "Family A wrapped data key, after", bytes: na.wrapped, layout: "wrap" },
          { label: "Title ciphertext (not rewritten)", bytes: title, layout: "field" },
        ],
        state: next,
      };
    }
    case "rotate-dek": {
      const newDek = randomBytes(KEY_LEN);
      const blobs = {
        title: await reencryptField(a.dek, newDek, rec.blobs.title, a.id, recordContext(rec.id, TITLE_COLUMN)),
        body: await reencryptField(a.dek, newDek, rec.blobs.body, a.id, recordContext(rec.id, BODY_COLUMN)),
      };
      const na: FamilyState = { ...a, dek: newDek, wrapped: await kmsWrap(state.master.key, newDek, a.id), keyVersion: a.keyVersion + 1 };
      const next: LabState = {
        ...state,
        families: state.families.map((f) => (f.label === "A" ? na : f)),
        record: { ...rec, blobs },
      };
      const fresh = await read(newDek, blobs.title, a.id, rec.id);
      const oldUnderNew = await read(newDek, title, a.id, rec.id);
      const oldUnderOld = await read(a.dek, title, a.id, rec.id);
      return {
        outcome: equalBytes(blobs.title, title) ? "unchanged" : "reencrypted",
        summary: `Both fields were decrypted under the old data key and encrypted under the new one, each with a fresh nonce. Family A's key version went from ${a.keyVersion} to ${na.keyVersion}. Family B was not touched.`,
        trace: fresh,
        checks: [
          readCheck("The old title ciphertext, with the new key", oldUnderNew.ok),
          readCheck("The old title ciphertext, with the old key (a copy taken before the rotation)", oldUnderOld.ok),
          { label: "Family B's wrapped data key", tone: "info", word: equalBytes(family(next, "B").wrapped, b.wrapped) ? "Unchanged" : "Changed" },
        ],
        bytes: [
          { label: "Title ciphertext, before", bytes: title, layout: "field" },
          { label: "Title ciphertext, after", bytes: blobs.title, layout: "field" },
          { label: "Family A wrapped data key, after", bytes: na.wrapped, layout: "wrap" },
        ],
        state: next,
      };
    }
  }
}
