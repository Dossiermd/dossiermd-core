/** Twin: app/services/file_safety.py ↔ Android ui/FileSafety.kt ↔ iOS UI/FileSafety.swift.
 * Both classifyFile and safeFileName change together. Identification never grants scan approval. */
export const SIGNATURE_BYTES = 65_536;
export const UNSUPPORTED_PREVIEW_COPY = "This file cannot be previewed. Download it to open it with a compatible app.";
export type FilePreviewKind = "image" | "pdf" | "text" | "docx" | "rtf" | "email" | "cda" | "dicom" | "unsupported";
export interface FileSafety {
  contentType: string;
  suffix: string;
  previewKind: FilePreviewKind;
  disposition: "inline" | "attachment";
  scanEligible: boolean;
}
export const BINARY_SAFETY: FileSafety = { contentType: "application/octet-stream", suffix: "bin", previewKind: "unsupported", disposition: "attachment", scanEligible: true };
const types: Record<string, readonly [string, string, FilePreviewKind]> = {
  png: ["image/png", "png", "image"], jpg: ["image/jpeg", "jpg", "image"], jpeg: ["image/jpeg", "jpg", "image"],
  webp: ["image/webp", "webp", "image"], gif: ["image/gif", "gif", "image"], bmp: ["image/bmp", "bmp", "image"],
  // Named, but never inline: only Safari can draw it.
  heic: ["image/heic", "heic", "unsupported"], heif: ["image/heic", "heic", "unsupported"],
  pdf: ["application/pdf", "pdf", "pdf"], txt: ["text/plain", "txt", "text"], csv: ["text/csv", "txt", "text"],
  md: ["text/markdown", "txt", "text"], log: ["text/plain", "txt", "text"], json: ["application/json", "txt", "text"], ket: ["text/plain", "txt", "text"],
  docx: ["application/vnd.openxmlformats-officedocument.wordprocessingml.document", "docx", "docx"],
  rtf: ["application/rtf", "rtf", "rtf"], eml: ["message/rfc822", "eml", "email"],
  cda: ["application/x-cdax", "cdax", "cda"], cdax: ["application/x-cdax", "cdax", "cda"],
  dcm: ["application/dicom", "dcm", "dicom"], dicom: ["application/dicom", "dcm", "dicom"],
};
export function fileMetadata(filename: string, declaredType: string | null): FileSafety {
  let name = filename;
  while (name && ". \t\r\n\v\f".includes(name[name.length - 1])) name = name.slice(0, -1);
  if (/[\x00-\x1f\x7f/\\]/.test(name)) return BINARY_SAFETY;
  const ext = name.includes(".") ? name.slice(name.lastIndexOf(".") + 1).toLowerCase() : "";
  const spec = Object.prototype.hasOwnProperty.call(types, ext) ? types[ext] : undefined;
  if (!spec) return BINARY_SAFETY;
  const [type, suffix, previewKind] = spec;
  const mime = (declaredType ?? "").split(";", 1)[0].replace(/^[ \t]+|[ \t]+$/g, "").toLowerCase();
  const compatible = ["", "application/octet-stream", type];
  if (previewKind === "text") compatible.push("text/plain");
  if (suffix === "heic") compatible.push("image/heif");
  if (previewKind === "rtf") compatible.push("text/rtf");
  if (previewKind === "cda") compatible.push("application/hl7-v3+xml");
  if (!compatible.includes(mime)) return BINARY_SAFETY;
  return { contentType: previewKind === "text" ? "text/plain" : type, suffix, previewKind,
    disposition: ["image", "pdf", "text"].includes(previewKind) ? "inline" : "attachment", scanEligible: true };
}
const ascii = (bytes: Uint8Array) => Array.from(bytes, (b) => String.fromCharCode(b)).join("");
const starts = (bytes: Uint8Array, text: string, offset = 0) =>
  bytes.length >= offset + text.length && [...text].every((c, i) => bytes[offset + i] === c.charCodeAt(0));
const vr = new Set("AE AS AT CS DA DS DT FD FL IS LO LT OB OD OF OL OV OW PN SH SL SQ SS ST SV TM UC UI UL UN UR US UT UV".split(" "));
const longVr = new Set("OB OD OF OL OV OW SQ UC UN UR UT".split(" "));
function dicom(head: Uint8Array): boolean {
  const b = head.subarray(0, 132);
  if (starts(b, "DICM", 128)) return true;
  if (b.length < 8) return false;
  const view = new DataView(b.buffer, b.byteOffset, b.byteLength);
  for (const little of [true, false]) {
    const group = view.getUint16(0, little), element = view.getUint16(2, little);
    if (group !== 2 && group !== 8) continue;
    const valueVr = ascii(b.subarray(4, 6));
    if (vr.has(valueVr)) {
      if (longVr.has(valueVr)) {
        if (b.length >= 12 && b[6] === 0 && b[7] === 0 && view.getUint32(8, little) <= b.length - 12) return true;
      } else if (view.getUint16(6, little) <= b.length - 8) return true;
    } else if (group === 8 && [5, 22, 24].includes(element) && view.getUint32(4, little) <= b.length - 8) return true;
  }
  return false;
}
/** An ISO file whose `ftyp` box names an HEVC still-image brand (AVIF names none). */
function heic(b: Uint8Array): boolean {
  if (!starts(b, "ftyp", 4)) return false;
  const end = Math.min(b.length, new DataView(b.buffer, b.byteOffset, b.byteLength).getUint32(0));
  // The major brand, then (past the 4-byte minor version) the compatible brands.
  for (let i = 8; i + 4 <= end; i += 4) {
    if (i !== 12 && ["heic", "heix", "heim", "heis"].some((brand) => starts(b, brand, i))) return true;
  }
  return false;
}
function signature(s: FileSafety, b: Uint8Array): boolean {
  if (s.previewKind === "text") {
    if (!b.length || b.includes(0)) return false;
    try { new TextDecoder("utf-8", { fatal: true }).decode(b, { stream: b.length === SIGNATURE_BYTES }); return true; } catch { return false; }
  }
  if (s.previewKind === "dicom") return dicom(b);
  if (s.previewKind === "email") {
    if (b.includes(0)) return false;
    const text = ascii(b).replace(/\r\n/g, "\n"), end = text.indexOf("\n\n");
    if (end < 0) return false;
    let seen = false;
    for (const line of text.slice(0, end).split("\n")) {
      if (/^[ \t]/.test(line)) { if (!seen) return false; continue; }
      const colon = line.indexOf(":");
      if (colon < 1 || !/^[\x21-\x7e]+$/.test(line.slice(0, colon))) return false;
      seen = true;
    }
    return seen;
  }
  if (s.previewKind === "cda") {
    let text = ascii(b).replace(/^\xef\xbb\xbf/, "").replace(/^[ \t\r\n]+/, "");
    if (text.startsWith("<?xml ")) {
      const end = text.indexOf("?>"); if (end < 0) return false;
      text = text.slice(end + 2).replace(/^[ \t\r\n]+/, "");
    }
    return /^<(?:[A-Za-z_][A-Za-z0-9_.-]*:)?ClinicalDocument(?=[ \t\r\n/>])/.test(text);
  }
  if (s.suffix === "heic") return heic(b);
  if (s.suffix === "webp") return starts(b, "RIFF") && starts(b, "WEBP", 8);
  if (s.suffix === "gif") return starts(b, "GIF87a") || starts(b, "GIF89a");
  const magic: Record<string, string> = { png: "\x89PNG\r\n\x1a\n", jpg: "\xff\xd8\xff", bmp: "BM", pdf: "%PDF-", docx: "PK\x03\x04", rtf: "{\\rtf" };
  return Object.prototype.hasOwnProperty.call(magic, s.suffix) && starts(b, magic[s.suffix]);
}
export function classifyFile(filename: string, declaredType: string | null, head: Uint8Array): FileSafety {
  if (head.length > SIGNATURE_BYTES) throw new Error("file_signature_limit");
  const s = fileMetadata(filename, declaredType);
  return signature(s, head) ? s : BINARY_SAFETY;
}
/** A fresh opaque file id (UUID v4) for a payload with none of its own (a public link, a generated
 *  export). Built from `getRandomValues`, NOT `crypto.randomUUID`, which exists only in a secure
 *  context: a self-hoster serving the SPA over plain http on a LAN would fail every such save
 *  (the same rule as `newIdempotencyKey`). */
export function newFileId(): string {
  const b = crypto.getRandomValues(new Uint8Array(16));
  b[6] = (b[6] & 0x0f) | 0x40;
  b[8] = (b[8] & 0x3f) | 0x80;
  const h = Array.from(b, (x) => x.toString(16).padStart(2, "0")).join("");
  return `${h.slice(0, 8)}-${h.slice(8, 12)}-${h.slice(12, 16)}-${h.slice(16, 20)}-${h.slice(20)}`;
}

/** Whether an id may name a file: a canonical UUID, nothing else. */
export function isSafeFileId(fileId: string): boolean {
  return /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(fileId);
}
/** The name becomes a saved file's name (and a path on native), so a non-UUID id throws rather
 *  than reaching one. TWIN: Android `safeFileName` ↔ iOS `safeFileName`. */
export function safeFileName(fileId: string, safety: FileSafety): string {
  if (!isSafeFileId(fileId)) throw new Error("safe_file_id");
  return `${fileId.toLowerCase()}.${safety.suffix}`;
}
/** Only known generated producers may choose these; never select from an uploaded name/header. */
export function generatedFileSafety(format: "zip" | "enc" | "json" | "csv" | "md" | "pdf"): FileSafety {
  const mime = { zip: "application/zip", enc: "application/octet-stream", json: "application/json", csv: "text/csv", md: "text/markdown", pdf: "application/pdf" };
  return { contentType: mime[format], suffix: format, previewKind: "unsupported", disposition: "attachment", scanEligible: false };
}
export async function classifyBlob(filename: string, declaredType: string | null, blob: Blob): Promise<FileSafety> {
  // Stored binary is a server refusal, not an invitation to sniff it back into a renderer.
  if (declaredType?.split(";")[0].trim().toLowerCase() === "application/octet-stream") return BINARY_SAFETY;
  return classifyFile(filename, declaredType, new Uint8Array(await blob.slice(0, SIGNATURE_BYTES).arrayBuffer()));
}
/** Photo filenames are not stored. As on the server, concrete MIME chooses a canonical probe name. */
export async function rasterBlob(blob: Blob): Promise<Blob | null> {
  const ext: Record<string, string> = { "image/png": "png", "image/jpeg": "jpg", "image/webp": "webp", "image/gif": "gif", "image/bmp": "bmp" };
  const s = await classifyBlob(`photo.${ext[blob.type] ?? "bin"}`, blob.type, blob);
  return s.previewKind === "image" ? blob.slice(0, blob.size, s.contentType) : null;
}
