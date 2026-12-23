/**
 * The file-type widget's samples and byte handling. Nothing here decides what a file is: every
 * verdict comes from fileMetadata and classifyFile in web/src/lib/fileSafety.ts. The samples are
 * cases of the shared golden corpus, read from the fixture itself, so a changed case changes the
 * page. fileSafety.test.ts runs each one through the real classifier.
 */
import { BINARY_SAFETY, SIGNATURE_BYTES, type FileSafety } from "@/lib/fileSafety";
import goldens from "../../../../../tests/fixtures/file_safety/goldens.json";

export type Golden = (typeof goldens)[number];

/** Corpus cases offered as samples, by id, with a label that describes the input only. */
export const SAMPLE_LABELS: { id: string; label: string }[] = [
  { id: "FS01_png", label: "A real PNG" },
  { id: "FS15_svg_named_png", label: "An SVG with a script, named .png" },
  { id: "FS13_html_as_pdf", label: "An HTML page, named .pdf" },
  { id: "FS23_legacy_conflict", label: "A PDF named .jpg" },
  { id: "FS21_pdf_openaction_js", label: "A PDF that runs a script when opened" },
  { id: "FS27_literal_html_text", label: "HTML markup in a .txt file" },
];

export type Sample = { label: string; golden: Golden };

export const SAMPLES: Sample[] = SAMPLE_LABELS.map(({ id, label }) => {
  const golden = goldens.find((g) => g.id === id);
  if (!golden) throw new Error(`No golden file-safety case ${id}`);
  return { label, golden };
});

/** "89504e47" → its bytes. */
export function hexToBytes(hex: string): Uint8Array<ArrayBuffer> {
  return Uint8Array.from(hex.match(/../g) ?? [], (b) => parseInt(b, 16));
}

/**
 * The bytes the classifier is given: at most SIGNATURE_BYTES from the start of the file, read
 * in the browser. The rest of the file is never read.
 */
export async function readHead(file: Blob): Promise<Uint8Array<ArrayBuffer>> {
  return new Uint8Array(await file.slice(0, SIGNATURE_BYTES).arrayBuffer());
}

/** A hex dump: offset, `perRow` bytes, and the printable ASCII beside them. */
export function hexDump(bytes: Uint8Array, limit: number, perRow = 8): string {
  const shown = bytes.subarray(0, limit);
  const rows: string[] = [];
  for (let at = 0; at < shown.length; at += perRow) {
    const row = Array.from(shown.subarray(at, at + perRow));
    const hex = row.map((b) => b.toString(16).padStart(2, "0")).join(" ").padEnd(perRow * 3 - 1, " ");
    const text = row.map((b) => (b >= 0x20 && b <= 0x7e ? String.fromCharCode(b) : ".")).join("");
    rows.push(`${at.toString(16).padStart(4, "0")}  ${hex}  ${text}`);
  }
  return rows.join("\n");
}

/** Whether a type was identified. Not the preview kind: a HEIC photo is identified but never drawn. */
export const known = (s: FileSafety): boolean => s.suffix !== BINARY_SAFETY.suffix;

/** The declared MIME type as the classifier takes it: a blank field is no declared type. */
export const declaredType = (text: string): string | null => (text === "" ? null : text);

/** "1 byte", "806 bytes", "65,536 bytes". */
export const byteCount = (n: number): string => `${n.toLocaleString("en-GB")} byte${n === 1 ? "" : "s"}`;
