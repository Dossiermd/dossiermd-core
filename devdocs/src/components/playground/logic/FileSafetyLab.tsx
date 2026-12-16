import { useId, useRef, useState } from "react";
import type { DragEvent } from "react";
import clsx from "clsx";
import { SIGNATURE_BYTES, classifyFile, fileMetadata, newFileId, safeFileName, type FileSafety } from "@/lib/fileSafety";
import { Button, Field, Lab, Output, Panel, Status, TextInput, Toggle } from "../kit";
import { literal, objectLiteral } from "./model";
import { CallResult, Rule, SourceLinks } from "./parts";
import { SAMPLES, byteCount, declaredType, hexDump, hexToBytes, readHead, type Sample } from "./fileSafetyLab";
import { FILE_SAFETY } from "./fileSafetySources";
import styles from "./logic.module.css";
import fs from "./fileSafety.module.css";

const HEX_SHORT = 64;
const HEX_LONG = 256;

type Subject = {
  name: string;
  mime: string;
  head: Uint8Array;
  /** The file's full size, when it is the reader's own file. */
  size: number | null;
  /** The corpus case, when it is a sample. */
  sample: Sample | null;
};

const fromSample = (sample: Sample): Subject => ({
  name: sample.golden.filename,
  mime: sample.golden.declared_type ?? "",
  head: hexToBytes(sample.golden.head_hex),
  size: null,
  sample,
});

const START = SAMPLES[0];

export default function FileSafetyLab() {
  const [subject, setSubject] = useState<Subject>(() => fromSample(START));
  const [long, setLong] = useState(false);
  const reset = () => {
    setSubject(fromSample(START));
    setLong(false);
  };
  return (
    <Lab
      title="File type check"
      summary="Ask the real classifyFile what a file is, using a sample from the shared corpus or a file from your computer. Your file never leaves this page."
      onReset={reset}
    >
      {() => <FileBody subject={subject} setSubject={setSubject} long={long} setLong={setLong} />}
    </Lab>
  );
}

const known = (s: FileSafety) => s.previewKind !== "unsupported";
const safetyLiteral = (s: FileSafety) => objectLiteral({ ...s });

function FileBody({ subject, setSubject, long, setLong }: { subject: Subject; setSubject: (s: Subject) => void; long: boolean; setLong: (l: boolean) => void }) {
  // One opaque id for the widget, minted the way the app mints one for a download.
  const [fileId] = useState(newFileId);
  const declared = declaredType(subject.mime);
  const byName = fileMetadata(subject.name, null);
  const claim = fileMetadata(subject.name, declared);
  const result = classifyFile(subject.name, declared, subject.head);
  const saveAs = safeFileName(fileId, result);
  const golden = subject.sample?.golden;
  const agrees = golden ? result.contentType === golden.expected_type && result.suffix === golden.expected_suffix && result.previewKind === golden.expected_kind : null;
  const set = (patch: Partial<Subject>) => setSubject({ ...subject, ...patch });
  const limit = long ? HEX_LONG : HEX_SHORT;

  const checks: [string, string][] = [
    ["The name", known(byName) ? `Names a listed type: ${byName.contentType}` : "Names no listed type, or holds a slash or a control character"],
    [
      "The declared type",
      !known(byName) ? "Not compared: the name already failed" : known(claim) ? (declared === null ? "None declared, which is allowed" : "Agrees with the name") : `Does not agree with the name`,
    ],
    ["The first bytes", !known(claim) ? "Not checked: the name or the declared type already failed" : known(result) ? "Match that type" : "Do not match that type"],
  ];

  return (
    <>
      <Rule fn="classifyFile(filename, declaredType, head) · safeFileName(fileId, safety)">
        The extension picks one type from a closed list, the declared MIME type must agree with it, and the
        first bytes must look like that type. A file that fails any step is unknown binary: saved
        as <code>.bin</code> and only ever downloaded. The saved name is an opaque id plus the identified
        suffix, never the uploaded name. None of this is a malware scan.
      </Rule>

      <Panel title="Samples from the shared corpus" hint="Each one is a case in tests/fixtures/file_safety/goldens.json, which the web, Android, iOS and server suites all assert.">
        <div className={styles.presetRow} role="group" aria-label="Samples">
          {SAMPLES.map((s) => (
            <Button key={s.golden.id} variant={subject.sample === s ? "primary" : "ghost"} aria-pressed={subject.sample === s} onClick={() => setSubject(fromSample(s))}>
              {s.label}
            </Button>
          ))}
        </div>
      </Panel>

      <FilePicker onPick={(name, mime, head, size) => setSubject({ name, mime, head, size, sample: null })} />

      <Panel title="What the file claims" hint="Edit either field to see how the verdict changes. A blank type means none was declared.">
        <div className={fs.fields}>
          <Field label="File name">
            {({ id }) => <TextInput id={id} mono value={subject.name} onChange={(e) => set({ name: e.target.value, sample: null })} />}
          </Field>
          <Field label="Declared MIME type">
            {({ id }) => <TextInput id={id} mono value={subject.mime} onChange={(e) => set({ mime: e.target.value, sample: null })} />}
          </Field>
        </div>
      </Panel>

      <Panel title="What the file holds">
        {subject.head.length === 0 ? (
          <p className={styles.note}>The file is empty, so no type can match.</p>
        ) : (
          <Output label={`First ${Math.min(limit, subject.head.length)} bytes, in hex`} value={hexDump(subject.head, limit)} />
        )}
        <p className={styles.note}>
          The classifier is given {byteCount(subject.head.length)}
          {subject.size !== null && subject.size > subject.head.length ? ` of ${byteCount(subject.size)}` : ""}. It reads at most{" "}
          {byteCount(SIGNATURE_BYTES)}.
        </p>
        {subject.head.length > HEX_SHORT ? (
          <div className={styles.inline}>
            <Toggle label={`Show the first ${HEX_LONG} bytes`} checked={long} onChange={setLong} />
          </div>
        ) : null}
      </Panel>

      <Panel tone="focus" title="Verdict">
        <div>
          <p className={styles.verdict} aria-live="polite">
            {known(result) ? <Status tone="ok">Identified as {result.contentType}</Status> : <Status tone="warn">Unknown binary: {result.contentType}</Status>}
            <span className={styles.muted}>{result.disposition === "inline" ? "May be served inline." : "Served only as a download."}</span>
          </p>
          <dl className={fs.checks}>
            {checks.map(([what, answer]) => (
              <div key={what} className={fs.check}>
                <dt>{what}</dt>
                <dd>{answer}</dd>
              </div>
            ))}
          </dl>
          <p className={styles.note}>
            The app would save it as <code className={fs.name}>{saveAs}</code>
          </p>
          {golden ? (
            <p className={styles.note}>
              The corpus expects <code>{golden.expected_type}</code>, saved as <code>.{golden.expected_suffix}</code>
              {agrees ? "; classifyFile agrees." : "; classifyFile disagrees."}
            </p>
          ) : null}
        </div>
        <CallResult
          lines={[
            [`classifyFile(${literal(subject.name)}, ${literal(declared)}, head /* ${byteCount(subject.head.length)} */)`, safetyLiteral(result)],
            [`safeFileName(${literal(fileId)}, safety)`, literal(saveAs)],
          ]}
        />
        <details className={styles.details}>
          <summary>How the first two checks were decided</summary>
          <CallResult
            label="fileMetadata: the name alone, then the name with the declared type"
            lines={[
              [`fileMetadata(${literal(subject.name)}, null)`, safetyLiteral(byName)],
              [`fileMetadata(${literal(subject.name)}, ${literal(declared)})`, safetyLiteral(claim)],
            ]}
          />
        </details>
      </Panel>

      <SourceLinks sources={FILE_SAFETY} />
    </>
  );
}

/** A drop zone over a real file input. Only the first SIGNATURE_BYTES of the file are read. */
function FilePicker({ onPick }: { onPick: (name: string, mime: string, head: Uint8Array, size: number) => void }) {
  const noteId = useId();
  const [dragging, setDragging] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const latest = useRef(0);

  const pick = (file: File) => {
    const turn = ++latest.current;
    setError(null);
    readHead(file).then(
      (head) => {
        if (turn === latest.current) onPick(file.name, file.type, head, file.size);
      },
      () => {
        if (turn === latest.current) setError("Your browser could not read that file.");
      },
    );
  };

  const onDrop = (e: DragEvent<HTMLDivElement>) => {
    e.preventDefault();
    setDragging(false);
    const file = e.dataTransfer.files[0];
    if (file) pick(file);
  };

  return (
    <div
      className={clsx(fs.drop, dragging && fs.dropActive)}
      onDragOver={(e) => {
        e.preventDefault();
        setDragging(true);
      }}
      onDragLeave={() => setDragging(false)}
      onDrop={onDrop}
    >
      <label className={fs.dropLabel}>
        <input
          type="file"
          className={fs.fileInput}
          aria-describedby={noteId}
          onChange={(e) => {
            const file = e.target.files?.[0];
            if (file) pick(file);
            e.target.value = "";
          }}
        />
        <span className={fs.dropButton}>Choose a file</span>
        <span className={fs.dropOr}>or drop one here</span>
      </label>
      <p id={noteId} className={fs.dropNote}>
        Your file never leaves this page. The widget reads its first {byteCount(SIGNATURE_BYTES)} in your browser; nothing
        is uploaded or stored.
      </p>
      {error ? (
        <p className={fs.dropNote} role="alert">
          {error}
        </p>
      ) : null}
    </div>
  );
}
