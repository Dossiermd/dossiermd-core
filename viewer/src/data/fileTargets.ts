import { BINARY_SAFETY, fileMetadata, type FilePreviewKind, type FileSafety } from "@/lib/fileSafety";
import { isFileServable } from "@/lib/fileScan";

/** No URL decoding or path rewriting: a target is a file already present in the archive. */
export function safeArchiveTarget(path: string | null | undefined, kind: "document" | "photo" | "preview"): string | null {
  if (!path || /[\x00-\x20\x7f\\%?#:]/.test(path) || path.startsWith("/")) return null;
  if (path.split("/").some(part => !part || part === "." || part === "..")) return null;
  const suffix = path.slice(path.lastIndexOf(".") + 1);
  const allowed = kind === "preview" ? ["png"] : kind === "photo" ? ["png", "jpg", "webp", "gif", "bmp"] : ["png", "jpg", "webp", "gif", "bmp", "pdf", "txt", "docx", "rtf", "eml", "cdax", "dcm", "bin"];
  return allowed.includes(suffix) ? path : null;
}
interface FileRow {
  file_path?: string | null; content_type?: string | null; scan_status?: string | null;
  /** The exporter's byte-classified type for the file AT `file_path` (`content_type` stays the
   *  stored metadata, which can legitimately differ: a stored text/csv is exported as .txt). */
  file_content_type?: string | null;
  file_policy_version?: number; preview_kind?: string;
}
export function archiveFileSafety(row: FileRow): FileSafety | null {
  const path = safeArchiveTarget(row.file_path, "document");
  if (!path || !isFileServable(row.scan_status)) return null;
  const parts = path.split("/");
  const name = parts[parts.length - 1];
  // A `.bin` target is inert whatever the metadata says: it can only ever be a download.
  if (name.endsWith(".bin")) return BINARY_SAFETY;
  // An attested archive names the classifier's type for these bytes; a legacy one has only the
  // stored metadata, which must then agree with the path by itself. Absent attests nothing.
  const attested = (row.file_policy_version === 1 ? row.file_content_type : row.content_type) ?? null;
  const safety = fileMetadata(name, attested);
  return safety.previewKind !== "unsupported" && safety.contentType === attested ? safety : null;
}
export function archivePreviewKind(row: FileRow): FilePreviewKind {
  const safety = archiveFileSafety(row);
  return row.file_policy_version === 1 && safety && row.preview_kind === safety.previewKind ? safety.previewKind : "unsupported";
}
