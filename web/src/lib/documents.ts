import { fileMetadata, type FilePreviewKind } from "./fileSafety";
import { escapeMarkupText } from "./outputEncoding";
import {
  AtSign,
  ClipboardList,
  FileText,
  FlaskConical,
  type LucideIcon,
  Mail,
  Moon,
  Pill,
  ScanLine,
  ShieldCheck,
  Syringe,
} from "lucide-react";
import type { DocumentType, ParseStatus } from "./types";

/** Twin: Android/iOS DocumentOut.displayName. File operations keep the original filename. */
export function documentName(doc: { filename: string; display_name?: string | null }): string {
  return doc.display_name ?? doc.filename;
}

/** Canonical destination for reviewing readings found in one document. */
export function documentReviewPath(documentId: string, memberId: string): string {
  const params = new URLSearchParams({ doc: documentId, member: memberId });
  return `/documents/extract?${params.toString()}`;
}

// A distinct icon per document type for list rows. Twin: Android `documentTypeIcon` in
// ui/Documents.kt ↔ iOS Screens/DocumentRows.swift — keep the mapping in sync.
const DOCUMENT_TYPE_ICONS: Record<DocumentType, LucideIcon> = {
  letter: Mail,
  lab_report: FlaskConical,
  imaging: ScanLine,
  sleep_study: Moon,
  discharge_summary: ClipboardList,
  prescription: Pill,
  vaccination_record: Syringe,
  insurance: ShieldCheck,
  email: AtSign,
  other: FileText,
};

export function documentTypeIcon(t: DocumentType): LucideIcon {
  return DOCUMENT_TYPE_ICONS[t] ?? FileText;
}

export const DOCUMENT_TYPES: { value: DocumentType; label: string }[] = [
  { value: "letter", label: "Letter" },
  { value: "lab_report", label: "Lab report" },
  { value: "imaging", label: "Imaging" },
  { value: "sleep_study", label: "Sleep study" },
  { value: "discharge_summary", label: "Discharge summary" },
  { value: "prescription", label: "Prescription" },
  { value: "vaccination_record", label: "Vaccination record" },
  { value: "insurance", label: "Insurance" },
  { value: "email", label: "Email" },
  { value: "other", label: "Other" },
];

const TYPE_LABELS = Object.fromEntries(DOCUMENT_TYPES.map((t) => [t.value, t.label]));

export function documentTypeLabel(t: DocumentType): string {
  return TYPE_LABELS[t] ?? t;
}

export function formatBytes(n: number): string {
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(0)} KB`;
  return `${(n / (1024 * 1024)).toFixed(1)} MB`;
}

/** Why `files` can't be sent — the first one over the cap — or null when they all fit (or the
 *  cap is unknown). The cap comes from `useUploadLimits` (lib/useUploadLimits.ts). */
export function oversizeMessage(files: File[], capBytes: number | null): string | null {
  if (capBytes == null) return null;
  const big = files.find((f) => f.size > capBytes);
  return big
    ? `${big.name} is ${formatBytes(big.size)}. Files can be up to ${formatBytes(capBytes)}.`
    : null;
}

export type ViewerKind = FilePreviewKind;

/** Conservative metadata hint only; every renderer validates bounded bytes. */
export function viewerKind(contentType: string, filename: string): ViewerKind {
  return fileMetadata(filename, contentType).previewKind;
}

/** Whether a collection is a scan study, so the DICOM series/advanced viewers and slice previews
 *  apply: typed Imaging (a list row knows only the type), or holding a DICOM file. A filed email
 *  (type "email") never is — it opens as a list of files. ↔ Android/iOS collection detail, which
 *  offer the series viewer only over DICOM slices. */
export function isScanCollection(
  documentType: DocumentType,
  docs: readonly { content_type: string; filename: string }[] = [],
): boolean {
  if (documentType === "email") return false;
  return (
    documentType === "imaging" ||
    docs.some((d) => viewerKind(d.content_type, d.filename) === "dicom")
  );
}

/** A CDA never needs a DTD, and without one no entity can be declared — so refusing any
 *  `<!DOCTYPE`/`<!ENTITY` (any case) before parsing is the entity guard on every client, whatever
 *  its parser supports. TWIN: Android `hasXmlDeclarations` (`ui/CdaViewer.kt`) ↔ iOS
 *  `hasXmlDeclarations` (`Screens/CdaViewer.swift`). */
export function hasXmlDeclarations(xml: string): boolean {
  return /<!(?:DOCTYPE|ENTITY)/i.test(xml);
}

/** The one text a CDA preview scans and parses: strict UTF-8 with one leading BOM dropped, or
 *  null — not UTF-8 (an ISO-8859-1 "5 µg" must not render with replacement characters), or
 *  decoded to any U+0000, which is how a BOM-less UTF-16/UTF-32 file reads, its declarations
 *  hidden between NULs from `hasXmlDeclarations` while a parser that sniffs the bytes would find
 *  them. Null is the "cannot be previewed, download it" fallback. TWIN: Android `decodeCdaText`
 *  (`ui/CdaViewer.kt`) ↔ iOS `decodeCdaText` (`Screens/CdaViewer.swift`). */
export function decodeCdaText(bytes: ArrayBuffer | Uint8Array): string | null {
  let text: string;
  try {
    text = new TextDecoder("utf-8", { fatal: true }).decode(bytes);
  } catch {
    return null;
  }
  return text.includes("\u0000") ? null : text;
}

/** Render an HL7 CDA / NHS CDA (.cdax) XML document to safe narrative HTML — the
 *  document title plus each section's title + narrative text. Namespace-agnostic
 *  (CDA uses urn:hl7-org:v3). Returns "" if it isn't a CDA ClinicalDocument. The
 *  caller MUST sanitise the result (DOMPurify) before rendering, and decodes the bytes with
 *  `decodeCdaText`. Any DOCTYPE/ENTITY declaration is refused before parsing
 *  (`hasXmlDeclarations`). TWIN: Android
 *  `ui/CdaViewer.kt` `cdaToText` ↔ iOS `Screens/CdaViewer.swift` `cdaToText`. */
export function cdaToHtml(xml: string): string {
  if (hasXmlDeclarations(xml)) return "";
  const doc = new DOMParser().parseFromString(xml, "application/xml");
  if (doc.querySelector("parsererror")) return "";
  const root = doc.documentElement;
  if (!root || root.localName.toLowerCase() !== "clinicaldocument") return "";
  const esc = escapeMarkupText;
  const textOf = (el: Element) => (el.textContent || "").replace(/\s+/g, " ").trim();
  const parts: string[] = [];
  const titleEl = Array.from(root.children).find((c) => c.localName.toLowerCase() === "title");
  if (titleEl && textOf(titleEl)) parts.push(`<h2>${esc(textOf(titleEl))}</h2>`);
  for (const sec of Array.from(root.getElementsByTagNameNS("*", "section"))) {
    let t = "";
    let body = "";
    for (const child of Array.from(sec.children)) {
      const ln = child.localName.toLowerCase();
      if (ln === "title") t = textOf(child);
      else if (ln === "text") body = textOf(child);
    }
    if (t || body) {
      parts.push(
        `<section>${t ? `<h3>${esc(t)}</h3>` : ""}${body ? `<p>${esc(body)}</p>` : ""}</section>`,
      );
    }
  }
  return parts.join("\n");
}

/** Light RFC-822 parse for previewing an .eml: key headers + a best-effort plain-text
 *  body (prefers a text/plain MIME part; strips a simple HTML part otherwise).
 *  TWIN: Android `ui/EmailPreview.kt` ↔ iOS `UI/EmailPreview.swift` — vectors E1–E9 in
 *  documents.test.ts ↔ TwinLogicTest.kt ↔ TwinLogicTests.swift. The preview text built from it
 *  inline in components/DocumentPreview.tsx is the mobile `emailPreviewText`; a body longer than
 *  EMAIL_PREVIEW_MAX_CHARS is cut and `truncated` adds PREVIEW_SHORTENED_NOTE after it. */
/** Linear equivalents of the old HTML test/style/tag regexes. An unclosed style stays
 * in the text, just as before; a later opener never restarts a scan of the remaining body.
 * Twins: Android ui/EmailPreview.kt ↔ iOS UI/EmailPreview.swift. */
function emailHtmlText(body: string): string {
  const lastClose = body.lastIndexOf(">");
  let hasTag = false;
  for (let i = 0; i + 1 < lastClose; i++) {
    const letter = body.charCodeAt(i + 1) | 32;
    if (body[i] === "<" && letter >= 97 && letter <= 122) { hasTag = true; break; }
  }
  if (!hasTag) return body;
  // Only ASCII markers are case-insensitive; offsets continue to refer to the original string.
  const markerAt = (at: number, marker: string) => {
    for (let k = 0; k < marker.length; k++) {
      const code = body.charCodeAt(at + k);
      if ((code >= 65 && code <= 90 ? code + 32 : code) !== marker.charCodeAt(k)) return false;
    }
    return true;
  };
  const pieces: string[] = [];
  let styleStart = -1;
  let copied = 0;
  for (let i = 0; i < body.length; i++) {
    if (styleStart < 0 && markerAt(i, "<style")) styleStart = i;
    else if (styleStart >= 0 && markerAt(i, "</style>")) {
      pieces.push(body.slice(copied, styleStart));
      copied = i + 8;
      styleStart = -1;
      i += 7;
    }
  }
  pieces.push(body.slice(copied));
  const withoutStyles = pieces.join("");
  const text: string[] = [];
  let tagStart = -1;
  copied = 0;
  for (let i = 0; i < withoutStyles.length; i++) {
    if (tagStart < 0 && withoutStyles[i] === "<" && i + 1 < withoutStyles.length && withoutStyles[i + 1] !== ">") tagStart = i;
    else if (tagStart >= 0 && withoutStyles[i] === ">") {
      text.push(withoutStyles.slice(copied, tagStart), " ");
      copied = i + 1;
      tagStart = -1;
    }
  }
  text.push(withoutStyles.slice(copied));
  return text.join("");
}

/** ECMAScript WhiteSpace + LineTerminator; paired with the native email-preview twins. */
function emailIsJsSpace(code: number): boolean {
  return (code >= 9 && code <= 13) || code === 32 || code === 160 || code === 5760 ||
    (code >= 8192 && code <= 8202) || code === 8232 || code === 8233 || code === 8239 ||
    code === 8287 || code === 12288 || code === 65279;
}

/** The most body text an .eml preview lays out, in UTF-16 code units: a multi-megabyte
 *  body in one text block freezes the page. A cut never splits a surrogate pair.
 *  TWIN: Android `ui/EmailPreview.kt` ↔ iOS `UI/EmailPreview.swift` (same constant and note). */
export const EMAIL_PREVIEW_MAX_CHARS = 100_000;
export const PREVIEW_SHORTENED_NOTE = "Preview shortened. Download the original to read all of it.";

export function parseEmail(raw: string): { headers: Record<string, string>; body: string; truncated: boolean } {
  const sep = raw.search(/\r?\n\r?\n/);
  const headerBlock = sep >= 0 ? raw.slice(0, sep) : raw;
  let body = sep >= 0 ? raw.slice(sep).replace(/^\r?\n\r?\n/, "") : "";
  // Unfold folded headers, then pick the ones worth showing.
  const unfolded = headerBlock.replace(/\r?\n[ \t]+/g, " ");
  const headers: Record<string, string> = {};
  for (const line of unfolded.split(/\r?\n/)) {
    // The old whitespace prefix and value capture overlapped on malformed lines. Consume
    // each region once, preserving the anchored ASCII name and JavaScript dot/whitespace rules.
    let colon = -1;
    for (let i = 0; i < line.length; i++) {
      const code = line.charCodeAt(i);
      if (code === 58) { colon = i; break; }
      if (code !== 45 && !(code >= 65 && code <= 90) && !(code >= 97 && code <= 122)) break;
    }
    if (colon <= 0) continue;
    let valueStart = colon + 1;
    while (valueStart < line.length && emailIsJsSpace(line.charCodeAt(valueStart))) valueStart++;
    let valid = true;
    for (let i = valueStart; i < line.length; i++) {
      const code = line.charCodeAt(i);
      if (code === 10 || code === 13 || code === 8232 || code === 8233) { valid = false; break; }
    }
    if (valid) headers[line.slice(0, colon).toLowerCase()] = line.slice(valueStart);
  }
  // If multipart, try to surface a text/plain part; else strip tags from HTML.
  const boundary = headers["content-type"]?.match(/boundary="?([^";]+)"?/i)?.[1];
  if (boundary) {
    const parts = body.split(`--${boundary}`);
    const plain = parts.find((p) => /content-type:\s*text\/plain/i.test(p));
    const chosen = plain ?? parts.find((p) => /content-type:\s*text\/html/i.test(p)) ?? "";
    const partSep = chosen.search(/\r?\n\r?\n/);
    body = partSep >= 0 ? chosen.slice(partSep) : chosen;
  }
  body = emailHtmlText(body);
  body = body.replace(/=\r?\n/g, "").replace(/&nbsp;/g, " ").replace(/\n{3,}/g, "\n\n").trim();
  const capped = cappedPreviewText(body);
  return { headers, body: capped.text, truncated: capped.truncated };
}

/** A plain-text preview cut at EMAIL_PREVIEW_MAX_CHARS UTF-16 units, never mid surrogate pair —
 *  the `.eml` body and plain-text/RTF document previews. Twin: iOS `cappedPreviewText`. */
export function cappedPreviewText(text: string): { text: string; truncated: boolean } {
  if (text.length <= EMAIL_PREVIEW_MAX_CHARS) return { text, truncated: false };
  const lead = text.charCodeAt(EMAIL_PREVIEW_MAX_CHARS - 1);
  return { text: text.slice(0, lead >= 0xd800 && lead <= 0xdbff ? EMAIL_PREVIEW_MAX_CHARS - 1 : EMAIL_PREVIEW_MAX_CHARS), truncated: true };
}

/** Crude RTF → plain text: enough to read a letter, not a full renderer. */
export function rtfToText(rtf: string): string {
  return rtf
    .replace(/\\par[d]?/g, "\n")
    .replace(/\{\\\*?[^{}]*\}/g, "")
    .replace(/\\'[0-9a-fA-F]{2}/g, "")
    .replace(/\\[a-zA-Z]+-?\d* ?/g, "")
    .replace(/[{}]/g, "")
    .replace(/\n{3,}/g, "\n\n")
    .trim();
}

export const PARSE_STATUS_LABELS: Record<ParseStatus, string> = {
  pending: "Queued",
  processing: "Parsing…",
  parsed: "Parsed",
  failed: "Parse failed",
  skipped: "Not parsed",
};
