/**
 * One document, shown as far as a `file://` page honestly can.
 *
 * The archive already holds the real file — decrypted, in its original format, at the path
 * the row carries — so this points a browser at it rather than decoding anything: images
 * render only with exporter attestation, PDFs are sandboxed, and other safe targets download. The path is validated and used
 * **without rewriting** from `DocumentRow.file_path` (the exporter writes it, `documents/<person>/…`,
 * relative to `index.html`); reconstructing it from the person's slug and the filename would
 * be a second spelling of the same fact, and the first mismatch would be a dead link.
 *
 * DICOM is the one format with no browser support: the exporter pre-rendered a PNG where it
 * could (`boot.previews`), and where it could not it said WHY — which is shown, because "we
 * skipped this and here's the reason" is the honest answer and "nothing here" is not.
 *
 * A file that was still being checked for viruses, or was removed by the check, when the
 * archive was made rides as its data row alone: it gets the app's own
 * scan label (`@/lib/fileScan`, the frozen copy) and no link at all.
 */
import { documentTypeLabel, formatBytes } from "@/lib/documents";
import { FILE_UNAVAILABLE_LABEL, SCAN_BLOCKED_HINT, isFileServable, scanStatusLabel } from "@/lib/fileScan";
import { isSafeFileId, safeFileName, UNSUPPORTED_PREVIEW_COPY } from "@/lib/fileSafety";
import { archiveFileSafety, archivePreviewKind, safeArchiveTarget } from "~/data/fileTargets";
import { cn } from "@/lib/utils";
import { Badge } from "@dossiermd/shared/ui/badge";
import { Download } from "lucide-react";
import type { PreviewEntry } from "~/data/contract";
import type { DocumentRow } from "~/data/datasets";

/** The archive-relative link to a document's real bytes — always the row's own `file_path` —
 *  or null when the archive holds none (a file not servable at export). */
export function documentHref(doc: DocumentRow): string | null {
  // The safe download name is the row's own UUID, so a row without one gets no target at all.
  return archiveFileSafety(doc) && isSafeFileId(doc.id) ? safeArchiveTarget(doc.file_path, "document") : null;
}

/** The app's scan label ("Checking file…" / "Removed") for a file the archive holds no bytes
 *  of, or the app's "Original not included" for any other row without bytes (an imported
 *  metadata-only document); nothing for one it does. */
export function ScanBadge({ doc }: { doc: DocumentRow }) {
  const label = scanStatusLabel(doc.scan_status) ?? (doc.file_path ? null : FILE_UNAVAILABLE_LABEL);
  if (!label) return null;
  return (
    <Badge variant="outline" className="shrink-0">
      {label}
    </Badge>
  );
}

const PENDING_IN_ARCHIVE =
  "This file was still being checked for viruses when this archive was made, so the archive doesn't include it. Export a new archive once the check has finished to include it.";

// A servable row whose bytes are missing anyway (lost at export): no scan story to tell.
const NOT_INCLUDED = "This file wasn't included in the archive.";

function NotInArchive({ doc }: { doc: DocumentRow }) {
  if (doc.file_path && isFileServable(doc.scan_status)) {
    return (
      <div className="space-y-2 rounded-lg border border-dashed border-border bg-muted/40 px-4 py-6">
        <p className="text-sm font-medium text-foreground">{UNSUPPORTED_PREVIEW_COPY}</p>
        <p className="text-sm text-muted-foreground">
          Import this archive and export it again to create safe file links.
        </p>
      </div>
    );
  }
  return (
    <div className="space-y-2 rounded-lg border border-dashed border-border bg-muted/40 px-4 py-6">
      <ScanBadge doc={doc} />
      <p className="text-sm text-muted-foreground">
        {doc.scan_status === "blocked"
          ? SCAN_BLOCKED_HINT
          : isFileServable(doc.scan_status)
            ? NOT_INCLUDED
            : doc.scan_status === "pending" ? PENDING_IN_ARCHIVE : NOT_INCLUDED}
      </p>
    </div>
  );
}

export function DownloadLink({
  doc,
  href,
  label,
}: {
  doc: DocumentRow;
  href: string;
  label?: string;
}) {
  const safety = archiveFileSafety(doc);
  if (!safety || href !== documentHref(doc)) return null;
  return (
    <a
      href={href}
      download={safeFileName(doc.id, safety)}
      className="inline-flex min-h-[44px] items-center gap-1.5 rounded-xl border border-border bg-card px-3.5 py-2 text-sm font-medium text-foreground transition-colors hover:bg-accent focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2"
    >
      <Download className="size-4" aria-hidden />
      {label ?? `Save ${doc.display_name ?? doc.filename}`}
    </a>
  );
}

export function DocumentPreview({
  doc,
  preview,
}: {
  doc: DocumentRow;
  /** This document's pre-rendered preview from `boot.previews`, when it has one. */
  preview?: PreviewEntry;
}) {
  const href = documentHref(doc);
  if (href === null) return <NotInArchive doc={doc} />;
  const kind = archivePreviewKind(doc);
  const describedAs = `${doc.display_name ?? doc.filename} — ${documentTypeLabel(doc.document_type)}`;

  if (kind === "image") {
    return (
      <figure className="space-y-3">
        <img
          src={href}
          alt={describedAs}
          className="max-h-[70vh] w-full rounded-lg border border-border bg-card object-contain"
        />
        <figcaption className="flex flex-wrap items-center gap-3">
          <DownloadLink doc={doc} href={href} />
          <span className="text-xs text-muted-foreground">{formatBytes(doc.size_bytes)}</span>
        </figcaption>
      </figure>
    );
  }

  if (kind === "pdf") {
    return (
      <div className="space-y-3">
        <iframe
          sandbox=""
          referrerPolicy="no-referrer"
          src={href}
          title={describedAs}
          className="h-[70vh] w-full rounded-lg border border-border bg-card"
        />
        <div className="flex flex-wrap items-center gap-3">
          <DownloadLink doc={doc} href={href} />
          <span className="text-xs text-muted-foreground">
            {UNSUPPORTED_PREVIEW_COPY}
          </span>
        </div>
      </div>
    );
  }

  if (kind === "dicom") {
    return (
      <div className="space-y-3">
        <DicomPreview doc={doc} preview={preview} />
        <DownloadLink doc={doc} href={href} label={`Save ${doc.display_name ?? doc.filename} (DICOM)`} />
      </div>
    );
  }

  return (
    <div className="space-y-3">
      <p className="text-sm text-muted-foreground">
        {UNSUPPORTED_PREVIEW_COPY}
      </p>
      <DownloadLink doc={doc} href={href} />
    </div>
  );
}

/** The scan's pre-rendered still, or the exporter's own reason there isn't one. Both states
 *  fill the SAME box, so a study grid of mixed slices doesn't jump around. */
export function DicomPreview({
  doc,
  preview,
  className = "h-[60vh]",
}: {
  doc: DocumentRow;
  preview?: PreviewEntry;
  /** Sizing for the box; the contents fit inside it either way. */
  className?: string;
}) {
  const path = archivePreviewKind(doc) === "dicom" && preview && "path" in preview ? safeArchiveTarget(preview.path, "preview") : null;
  const has = path && preview && "path" in preview;
  return (
    <div
      className={cn(
        "flex items-center justify-center overflow-hidden rounded-lg border",
        has ? "border-border bg-black" : "border-dashed border-border bg-muted/40 px-4 py-6",
        className,
      )}
    >
      {has ? (
        <img
          src={path!}
          width={preview.w}
          height={preview.h}
          alt={`Preview of ${doc.display_name ?? doc.filename}`}
          className="max-h-full max-w-full object-contain"
        />
      ) : (
        <p className="text-center text-sm text-muted-foreground">
          No preview was generated for this scan
          {preview && "skipped" in preview ? ` — ${preview.skipped}` : ""}.
        </p>
      )}
    </div>
  );
}
