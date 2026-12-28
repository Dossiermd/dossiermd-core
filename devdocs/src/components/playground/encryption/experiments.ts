/**
 * The lab's state and its experiments. Each experiment states what it does, the question the
 * reader predicts, and the answer the server's code gives; experiments.test.ts runs every one
 * and checks the answer is what actually happens.
 */
import {
  BODY_COLUMN,
  type Bytes,
  type FamilyKeys,
  HEADER_LEN,
  KEY_LEN,
  type ReadStep,
  SLOT_PRIVATE,
  SLOT_STANDARD,
  type Slot,
  TITLE_COLUMN,
  decryptField,
  encryptField,
  equalBytes,
  fieldAad,
  flipByte,
  NONCE_LEN,
  partAt,
  randomBytes,
  recordContext,
  reencryptField,
  toHex,
} from "./envelope";

export type FamilyLabel = "A" | "B";
export type FieldName = "title" | "body";

export type FamilyState = { label: FamilyLabel; id: string; keys: FamilyKeys };
export type RecordState = { id: string; plaintext: Record<FieldName, string>; blobs: Record<FieldName, Bytes> };

export type LabState = {
  families: FamilyState[];
  /** The record whose fields the lab encrypts. It belongs to Family A. */
  record: RecordState | null;
  /** A second record in Family A, used as the destination of a move. */
  otherRecordId: string;
};

export function emptyState(newId: () => string = () => crypto.randomUUID()): LabState {
  return { families: [], record: null, otherRecordId: newId() };
}

export function family(state: LabState, label: FamilyLabel): FamilyState {
  const f = state.families.find((x) => x.label === label);
  if (!f) throw new Error(`Family ${label} has not been created`);
  return f;
}

export function isReady(state: LabState): boolean {
  return state.families.length === 2 && state.record !== null;
}

// --- Set-up steps -------------------------------------------------------------------------

function newKeys(epoch: number): FamilyKeys {
  return { standard: randomBytes(KEY_LEN), private: randomBytes(KEY_LEN), epoch };
}

export function createFamilies(state: LabState, newId: () => string = () => crypto.randomUUID()): LabState {
  const families = (["A", "B"] as const).map((label) => ({ label, id: newId(), keys: newKeys(1) }));
  return { ...state, families, record: null };
}

export async function encryptRecord(state: LabState, plaintext: Record<FieldName, string>, newId: () => string = () => crypto.randomUUID()): Promise<LabState> {
  const a = family(state, "A");
  const id = state.record?.id ?? newId();
  const blobs = {
    title: await encryptField(a.keys, plaintext.title, a.id, recordContext(id, TITLE_COLUMN)),
    body: await encryptField(a.keys, plaintext.body, a.id, recordContext(id, BODY_COLUMN)),
  };
  return { ...state, record: { id, plaintext: { ...plaintext }, blobs } };
}

// --- Experiments --------------------------------------------------------------------------

export type ReadOutcome = "decrypts" | "fails";
export type StoreOutcome = "unchanged" | "reencrypted";
export type Outcome = ReadOutcome | StoreOutcome;

export type ExperimentId = "in-place" | "other-family" | "other-record" | "flip" | "swap" | "relabel" | "change-keys";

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
    does: "Decrypt the title with Family A's keys and the record's own context.",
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
    id: "relabel",
    title: "Relabel it as a private item",
    does: "Change the slot byte from 01, the standard key, to 02, the key for private items, and read the title with both keys at hand.",
    question: "with the other label, the title…",
    options: READ_OPTIONS,
    expected: "fails",
    changesState: false,
  },
  {
    id: "change-keys",
    title: "Change Family A's keys",
    does: "Make two new keys for Family A and re-encrypt the record's fields with them, as an owner does after someone who held the keys has left.",
    question: "the stored field ciphertext…",
    options: STORE_OPTIONS,
    expected: "reencrypted",
    changesState: true,
  },
];

export type Tone = "ok" | "fail" | "info";
export type Check = { label: string; tone: Tone; word: string };
export type ByteShow = { label: string; bytes: Uint8Array; layout: "field" | "key"; highlight?: number };

export type ExperimentResult = {
  outcome: Outcome;
  /** One plain sentence: what happened and why. */
  summary: string;
  /** The read path as FamilyCipher.decrypt runs it, when the experiment reads a field. */
  trace?: { context: string; step: ReadStep; slot?: Slot; plaintext?: string };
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

async function read(keys: FamilyKeys, blob: Bytes, familyId: string, recordId: string, column: string = TITLE_COLUMN) {
  const ctx = recordContext(recordId, column);
  const r = await decryptField(keys, blob, familyId, ctx);
  return { context: fieldAad(familyId, ctx), step: r.step, slot: r.slot, plaintext: r.ok ? r.plaintext : undefined, ok: r.ok };
}

export async function runExperiment(
  id: ExperimentId,
  state: LabState,
  flip: FlipOptions = { index: HEADER_LEN + NONCE_LEN, mask: 1 },
): Promise<ExperimentResult> {
  if (!isReady(state) || !state.record) throw new Error("Finish the set-up steps first");
  const a = family(state, "A");
  const b = family(state, "B");
  const rec = state.record;
  const title = rec.blobs.title;

  switch (id) {
    case "in-place": {
      const r = await read(a.keys, title, a.id, rec.id);
      return {
        outcome: r.ok ? "decrypts" : "fails",
        summary: "Same key, same context: the subkey is the one the writer derived and the associated data matches, so the tag verifies.",
        trace: r,
        checks: [],
        bytes: [{ label: "Title ciphertext", bytes: title, layout: "field" }],
      };
    }
    case "other-family": {
      const r = await read(b.keys, title, b.id, rec.id);
      const keyOnly = await read(b.keys, title, a.id, rec.id);
      const contextOnly = await read(a.keys, title, b.id, rec.id);
      return {
        outcome: r.ok ? "decrypts" : "fails",
        summary:
          "Family B reads with its own keys and its own family id in the context. Either difference alone is enough: the probes below change one at a time.",
        trace: r,
        checks: [
          readCheck("Probe: Family B's keys, Family A's context", keyOnly.ok),
          readCheck("Probe: Family A's keys, Family B's context", contextOnly.ok),
        ],
        bytes: [{ label: "Title ciphertext, unchanged, now in Family B", bytes: title, layout: "field" }],
      };
    }
    case "other-record": {
      const r = await read(a.keys, title, a.id, state.otherRecordId);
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
      const r = await read(a.keys, changed, a.id, rec.id);
      const part = partAt(title, index);
      return {
        outcome: r.ok ? "decrypts" : "fails",
        summary:
          `Byte ${index} (${part}) went from ${toHex(title.subarray(index, index + 1))} to ${toHex(changed.subarray(index, index + 1))}. ` +
          (part === "version" || part === "slot" || part === "epoch"
            ? "This byte is not encrypted, but it is part of the subkey and of the associated data, so the blob only opens with the label it was written with."
            : "The GCM tag covers the ciphertext and depends on the nonce, so the tag check fails."),
        trace: r,
        checks: [],
        bytes: [{ label: "Title ciphertext with one byte changed", bytes: changed, layout: "field", highlight: index }],
      };
    }
    case "swap": {
      const r = await read(a.keys, rec.blobs.body, a.id, rec.id);
      return {
        outcome: r.ok ? "decrypts" : "fails",
        summary:
          "Each field is sealed under its own context, record:<id>|<column>. The notes were sealed for the body column, so reading them as the title fails the tag check.",
        trace: r,
        checks: [],
        bytes: [{ label: "Notes ciphertext, now in the title column", bytes: rec.blobs.body, layout: "field" }],
      };
    }
    case "relabel": {
      const relabelled = flipByte(title, 1, SLOT_STANDARD ^ SLOT_PRIVATE);
      const r = await read(a.keys, relabelled, a.id, rec.id);
      return {
        outcome: r.ok ? "decrypts" : "fails",
        summary:
          "The slot chooses the key, so the reader now takes the private key, which never sealed this title. The slot is part of the subkey and of the associated data too, so the standard key does not open it under this label either.",
        trace: r,
        checks: [readCheck("Probe: the standard key, under the label 02", (await read({ ...a.keys, private: a.keys.standard }, relabelled, a.id, rec.id)).ok)],
        bytes: [{ label: "Title ciphertext with the slot changed to 02", bytes: relabelled, layout: "field", highlight: 1 }],
      };
    }
    case "change-keys": {
      const keys = newKeys(a.keys.epoch + 1);
      const blobs = {
        title: await reencryptField(a.keys, keys, rec.blobs.title, a.id, recordContext(rec.id, TITLE_COLUMN)),
        body: await reencryptField(a.keys, keys, rec.blobs.body, a.id, recordContext(rec.id, BODY_COLUMN)),
      };
      const next: LabState = {
        ...state,
        families: state.families.map((f) => (f.label === "A" ? { ...a, keys } : f)),
        record: { ...rec, blobs },
      };
      const fresh = await read(keys, blobs.title, a.id, rec.id);
      const oldUnderNew = await read(keys, title, a.id, rec.id);
      const oldUnderOld = await read(a.keys, title, a.id, rec.id);
      return {
        outcome: equalBytes(blobs.title, title) ? "unchanged" : "reencrypted",
        summary: `Both fields were decrypted with the old standard key and encrypted with the new one, each with a fresh nonce. Family A's key epoch went from ${a.keys.epoch} to ${keys.epoch}. Family B was not touched.`,
        trace: fresh,
        checks: [
          readCheck("The old title ciphertext, with the new keys", oldUnderNew.ok),
          readCheck("The old title ciphertext, with the old keys (a copy taken before the change)", oldUnderOld.ok),
          { label: "Family B's keys", tone: "info", word: family(next, "B") === b ? "Unchanged" : "Changed" },
        ],
        bytes: [
          { label: "Title ciphertext, before", bytes: title, layout: "field" },
          { label: "Title ciphertext, after", bytes: blobs.title, layout: "field" },
        ],
        state: next,
      };
    }
  }
}
