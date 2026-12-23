import { Download, FileQuestion } from "lucide-react";
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { toast } from "sonner";
import { FileScanBadge } from "@/components/FileScanBadge";
import { PdfPages } from "@/components/PdfPages";
import { Button, buttonVariants } from "@/components/ui/button";
import { FILE_UNAVAILABLE_ERROR, SCAN_BLOCKED_ERROR, SCAN_BLOCKED_HINT, SCAN_PENDING_ERROR, SCAN_PENDING_HINT, isFileServable } from "@/lib/fileScan";
import * as pendingUploads from "@/lib/pendingUploads";
import { LoadingScreen } from "@/components/ui/feedback";
import { api, ApiError, LOCAL_PHI_CLEARED_EVENT, MALWARE_DETECTED_MESSAGE, MALWARE_SCANNER_UNAVAILABLE_MESSAGE } from "@/lib/api";
import { renderDicom } from "@/lib/dicomRender";
import { PREVIEW_SHORTENED_NOTE, cappedPreviewText, cdaToHtml, decodeCdaText, parseEmail, rtfToText, type ViewerKind } from "@/lib/documents";
import { downloadBlob } from "@/lib/utils";
import { classifyBlob, isSafeFileId, newFileId, safeFileName, UNSUPPORTED_PREVIEW_COPY } from "@/lib/fileSafety";
import type { DocumentMeta } from "@/lib/types";

const PROSE_POLICY = {
  ALLOWED_TAGS: ["p", "br", "div", "span", "h1", "h2", "h3", "h4", "h5", "h6", "strong", "em", "b", "i", "u", "ul", "ol", "li", "blockquote", "pre", "code", "table", "thead", "tbody", "tr", "th", "td", "caption"],
  ALLOWED_ATTR: [], ALLOW_DATA_ATTR: false, ALLOW_ARIA_ATTR: false,
};

/** The metadata a stored document or an Inbox attachment needs for a preview. */
export type PreviewDoc = Pick<DocumentMeta, "id" | "filename" | "display_name" | "content_type" | "scan_status" | "file_available">;

export interface SafePreviewFile {
  downloadName: string;
  url: string; // object URL or data URL for the preview
  downloadUrl: string; // object URL of the ORIGINAL file
  file: Blob; // the original bytes: the CSP refuses fetch() of a blob: URL
  kind: ViewerKind;
  text: string | null;
  html: string | null; // sanitized HTML for docx
}

/** A 429/503 on the bytes (e.g. an Inbox attachment's budget) is a "try again", worded by
 *  the server's own `detail.message` — the api layer's sign-in wording for a 503 would mislead. */
function busyMessage(failure: unknown): string | null {
  if (!(failure instanceof ApiError) || (failure.status !== 429 && failure.status !== 503) || !failure.isApiResponse) return null;
  const detail = failure.detail as { message?: unknown } | string | null | undefined;
  return typeof detail === "string" ? detail : typeof detail?.message === "string" ? detail.message : failure.message;
}

export function SafeFilePreview({ title, loaded, allowDownload = true }: { title: string; loaded: SafePreviewFile; allowDownload?: boolean }) {
  const [unreadable, setUnreadable] = useState<Blob | null>(null);
  const save = allowDownload ? <a className={buttonVariants({variant: "outline"})} href={loaded.downloadUrl} download={loaded.downloadName}><Download /> Download original</a> : null;
  if (loaded.kind === "image") {
    return (
      <img
        src={loaded.url}
        alt={title}
        className="mx-auto max-h-full max-w-full object-contain"
      />
    );
  }
  if (loaded.kind === "pdf" && loaded.file !== unreadable) {
    return <div className="flex h-full flex-col gap-3">
      <PdfPages title={title} file={loaded.file} onFail={() => setUnreadable(loaded.file)} />
      {save && <div>{save}</div>}
    </div>;
  }
  if ((loaded.kind === "docx" || loaded.kind === "cda") && loaded.html !== null) {
    return (
      <div
        className="prose-doc h-full overflow-auto rounded-md border bg-card p-6"
        // mammoth (docx) / CDA narrative output, sanitized with DOMPurify before rendering.
        dangerouslySetInnerHTML={{ __html: loaded.html }}
      />
    );
  }
  if (
    (loaded.kind === "text" || loaded.kind === "rtf" || loaded.kind === "email") &&
    loaded.text !== null
  ) {
    return (
      <pre className="h-full overflow-auto whitespace-pre-wrap rounded-md border bg-muted p-4 text-sm">
        {loaded.text}
      </pre>
    );
  }
  return (
    <div className="flex h-full flex-col items-center justify-center gap-3 text-center text-muted-foreground">
      <FileQuestion className="size-10" />
      <p className="text-sm">{UNSUPPORTED_PREVIEW_COPY}</p>
      {allowDownload && <a className={buttonVariants({variant: "outline"})} href={loaded.downloadUrl} download={loaded.downloadName}>
        <Download /> Download
      </a>}
    </div>
  );
}

/** Inline document preview (decrypt → render), reused by the viewer dialog and the
 *  dedicated document page. Loads the blob on mount. `fill` makes it expand to its
 *  container (the dialog); otherwise it uses a fixed comfortable height. */
export function DocumentPreview({
  familyId,
  doc,
  fill = false,
  allowDicom = true,
  fallback,
  load,
  trustResponseType = false,
}: {
  familyId: string;
  doc: PreviewDoc;
  fill?: boolean;
  fallback?: ReactNode;
  /** False when the imaging_viewer flag is off (plan-tiered) — DICOM falls back to
   *  the download prompt. Defaults true so the public share viewer (a link the owner
   *  explicitly granted) always renders. */
  allowDicom?: boolean;
  /** Fetch bytes for an Inbox attachment; defaults to the stored-document route. */
  load?: (signal: AbortSignal) => Promise<Blob>;
  /** Use the server-validated MIME only; filenames must not re-promote Inbox attachments. */
  trustResponseType?: boolean;
}) {
  const fileId = useMemo(() => isSafeFileId(doc.id) ? doc.id : newFileId(), [familyId, doc.id]);
  const [loaded, setLoaded] = useState<SafePreviewFile | null>(null);
  const [loading, setLoading] = useState(true);
  // A failed load is its own state with a way out. Without it a dropped connection left
  // `loaded` null and the preview said "Decrypting…" forever (the toast came and went).
  const [error, setError] = useState(false);
  const [scanError, setScanError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0); // bumped by "Try again" to re-run the load
  const [showText, setShowText] = useState(false);
  const [downloadError, setDownloadError] = useState(false);
  const [downloading, setDownloading] = useState(false);
  const transfer = useRef<AbortController | null>(null);
  // Inline host callbacks must not restart the effect on every render.
  const loadRef = useRef(load);
  loadRef.current = load;
  // Background virus check: while pending, the uploading device opens its own local copy (no
  // server round trip); everywhere else a not-yet-servable file shows the badge, not a request.
  // The Blob itself, never fetch() of its blob: URL — the production CSP's connect-src has no blob:.
  const localBlob = doc.scan_status === "pending" ? pendingUploads.blobFor(doc.id) : null;
  const gated = !loadRef.current && !isFileServable(doc.scan_status, doc.file_available) && !localBlob;
  const fetchBlob = (signal: AbortSignal) =>
    loadRef.current
      ? loadRef.current(signal)
      : localBlob
        ? Promise.resolve(localBlob)
        : api.downloadDocument(familyId, doc.id, signal);

  useEffect(() => {
    if (gated) { setLoading(false); setLoaded(null); return; }
    let cancelled = false;
    const controller = new AbortController();
    transfer.current = controller;
    const createdUrls = new Set<string>();
    const ownUrl = (url: string) => {
      if (!url.startsWith("blob:")) return;
      if (cancelled) URL.revokeObjectURL(url);
      else createdUrls.add(url);
    };
    const revokeUrls = () => {
      for (const url of createdUrls) URL.revokeObjectURL(url);
      createdUrls.clear();
    };
    setLoading(true);
    setLoaded(null);
    setError(false); setScanError(null); setShowText(false); setDownloadError(false);
    const clear = () => {
      cancelled = true; controller.abort(); transfer.current?.abort();
      revokeUrls();
      setLoaded(null); setLoading(false); setError(true); setScanError(null);
    };
    window.addEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
    (async () => {
      try {
        let raw: Blob;
        try {
          raw = await fetchBlob(controller.signal);
        } catch (failure) {
          // The bytes never arrived: that is worth a retry.
          if (!cancelled) {
            const message = failure instanceof ApiError &&
              (failure.message === MALWARE_DETECTED_MESSAGE || failure.message === MALWARE_SCANNER_UNAVAILABLE_MESSAGE ||
                failure.message === SCAN_PENDING_ERROR || failure.message === SCAN_BLOCKED_ERROR)
              ? failure.message : busyMessage(failure);
            setError(true); setScanError(message);
            if (!message) toast.error("Couldn’t open this document");
          }
          return;
        }
        if (cancelled) return;
        const safety = await classifyBlob(doc.filename, trustResponseType ? raw.type : doc.content_type, raw);
        if (cancelled) return;
        let kind: ViewerKind = safety.previewKind;
        const blob = raw.slice(0, raw.size, safety.contentType);
        const downloadName = safeFileName(fileId, safety);
        const downloadUrl = URL.createObjectURL(blob);
        ownUrl(downloadUrl);
        let text: string | null = null;
        let html: string | null = null;
        let url = downloadUrl;

        try {
          if (kind === "text" || kind === "rtf") {
            const raw = await blob.text();
            const capped = cappedPreviewText(kind === "rtf" ? rtfToText(raw) : raw);
            text = capped.truncated ? `${capped.text}\n\n${PREVIEW_SHORTENED_NOTE}` : capped.text;
          } else if (kind === "email") {
            const { headers, body, truncated } = parseEmail(await blob.text());
            const head = (["from", "to", "date", "subject"] as const)
              .filter((h) => headers[h])
              .map((h) => `${h[0].toUpperCase() + h.slice(1)}: ${headers[h]}`)
              .join("\n");
            text = [head, body, truncated ? PREVIEW_SHORTENED_NOTE : ""].filter(Boolean).join("\n\n");
          } else if (kind === "docx") {
            const buf = await blob.arrayBuffer();
            const mammoth = await import("mammoth");
            const { default: DOMPurify } = await import("dompurify");
            const result = await mammoth.convertToHtml({ arrayBuffer: buf });
            html = DOMPurify.sanitize(result.value, PROSE_POLICY);
          } else if (kind === "cda") {
            const raw = decodeCdaText(await blob.arrayBuffer());
            const narrative = raw === null ? "" : cdaToHtml(raw);
            if (raw === null) {
              kind = "unsupported"; // not UTF-8 text: no guessed or NUL-padded rendering
            } else if (narrative) {
              const { default: DOMPurify } = await import("dompurify");
              html = DOMPurify.sanitize(narrative, PROSE_POLICY);
            } else {
              // Not a recognisable CDA — show the raw XML rather than nothing.
              kind = "text";
              text = raw;
            }
          } else if (kind === "dicom") {
            if (!allowDicom) {
              kind = "unsupported"; // imaging viewer gated — the download prompt shows
            } else {
              const image = await renderDicom(blob);
              if (image) {
                kind = "image";
                url = URL.createObjectURL(image);
                ownUrl(url);
              } else {
                kind = "unsupported";
              }
            }
          }
        } catch {
          // The download worked but the file won't decode (a corrupt .docx, a DICOM the
          // rasteriser can't read): a retry would fail the same way, so offer the file instead.
          if (!cancelled) {
            setLoaded({ url: downloadUrl, downloadUrl, downloadName, file: blob, kind: "unsupported", text: null, html: null });
          }
          return;
        }
        if (!cancelled) setLoaded({ url, downloadUrl, downloadName, file: blob, kind, text, html });
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => {
      cancelled = true; controller.abort(); transfer.current?.abort();
      window.removeEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
      revokeUrls();
    };
  }, [fileId, familyId, doc.id, doc.content_type, doc.filename, doc.scan_status, localBlob, gated, allowDicom, trustResponseType, attempt]);

  async function downloadOriginal() {
    if (localBlob) return;
    const controller = new AbortController();
    transfer.current = controller;
    setDownloading(true); setDownloadError(false);
    try {
      const blob = await fetchBlob(controller.signal);
      if (!controller.signal.aborted) {
        const safety = await classifyBlob(doc.filename, trustResponseType ? blob.type : doc.content_type, blob);
        if (!controller.signal.aborted) downloadBlob(blob.slice(0, blob.size, safety.contentType), safeFileName(fileId, safety));
      }
    } catch {
      if (!controller.signal.aborted) {setDownloadError(true); toast.error("Couldn’t download this document");}
    } finally { if (!controller.signal.aborted) setDownloading(false); }
  }

  if (gated) {
    return (
      <div className={fill ? "flex min-h-0 flex-1 flex-col gap-3" : "flex h-[60vh] flex-col gap-3"}>
        <div className="flex flex-1 flex-col items-center justify-center gap-3 text-center text-muted-foreground">
          <FileScanBadge status={doc.scan_status} fileAvailable={doc.file_available} />
          <p aria-hidden="true" className="max-w-sm text-sm">{doc.file_available === false ? FILE_UNAVAILABLE_ERROR : doc.scan_status === "pending" ? SCAN_PENDING_HINT : SCAN_BLOCKED_HINT}</p>
        </div>
      </div>
    );
  }

  return (
    <div className={fill ? "flex min-h-0 flex-1 flex-col gap-3" : "flex h-[60vh] flex-col gap-3"}>
      {loading ? <LoadingScreen label="Decrypting…" /> : error || !loaded ? <div className="space-y-3 overflow-y-auto">
        <p role="alert">{scanError ?? "Couldn’t load this document."}</p>
        <div className="flex flex-wrap gap-2">
          <Button variant="outline" onClick={() => setAttempt((n) => n + 1)}>Try again</Button>
          {!localBlob && <Button variant="outline" disabled={downloading} onClick={() => void downloadOriginal()}>Download original</Button>}
        </div>
        {downloadError && <p role="alert">The original could not be downloaded. Try again.</p>}
        {fallback}
      </div> : <>
        {fallback && <div className="flex shrink-0 flex-wrap gap-2">
          <Button variant="outline" onClick={() => setShowText(!showText)}>{showText ? "Show file preview" : "Read extracted text"}</Button>
          {!localBlob && loaded.kind !== "pdf" && loaded.kind !== "unsupported" && <a className={buttonVariants({variant: "outline"})} href={loaded.downloadUrl} download={loaded.downloadName}>Download original</a>}
        </div>}
        <div className="min-h-0 flex-1 overflow-y-auto">
          {showText ? fallback : <><SafeFilePreview title={doc.display_name ?? doc.filename} loaded={loaded} allowDownload={!localBlob} />{loaded.kind === "unsupported" && fallback}</>}
        </div>
      </>}
    </div>
  );
}
