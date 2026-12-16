import { useFeatureReadGate } from "@/lib/featureFlags";
import { useFeatureQuery } from "@/lib/useFeatureQuery";
import { ChevronLeft, ChevronRight, Download } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { Spinner } from "@/components/ui/feedback";
import { api } from "@/lib/api";
import { describeDicom, isViewableImageSlice, renderDicomToPng } from "@/lib/dicom";
import { classifyBlob, UNSUPPORTED_PREVIEW_COPY } from "@/lib/fileSafety";
import { isFileServable } from "@/lib/fileScan";
import { downloadSafeFile } from "@/lib/utils";
import type { DocumentMeta } from "@/lib/types";
import { documentName } from "@/lib/documents";

type SliceState = "loading" | "ready" | "unsupported" | "failed";

/**
 * Scrollable DICOM series viewer — moves through a collection's slices with a
 * slider / arrows / mouse wheel. Slices render on demand (current ± neighbours)
 * via the uncompressed rasteriser in `lib/dicom.ts`; compressed/multi-frame
 * slices show a download fallback (a full codec stack is a follow-up).
 */
export function DicomSeriesViewer({
  familyId,
  collectionId,
  name,
  trigger,
}: {
  familyId: string;
  collectionId: string;
  name: string;
  trigger: React.ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const [index, setIndex] = useState(0);
  const gate = useFeatureReadGate(["documents", "imaging_viewer"], `${familyId}|${collectionId}|${open}`);
  // doc id -> rendered image url ("" = downloaded but can't be decoded here). Missing = not loaded.
  const cache = useRef<Map<string, string>>(new Map());
  // doc id -> why it couldn't render (transfer-syntax label) when url is "".
  const reasons = useRef<Map<string, string>>(new Map());
  const inflight = useRef<Set<string>>(new Set());
  // Slices whose download failed. Kept apart from `cache` so a dropped connection is never
  // reported as "Unsupported DICOM", and never cached for good: "Try again" clears them.
  const failed = useRef<Set<string>>(new Set());
  // Bumped each time the dialog opens on a collection. A download writes back only into the
  // generation that started it. It is NOT gated on the render effect's cleanup: that effect
  // re-runs on every render (`docs` is a fresh array each time), so a neighbour slice landing
  // first "cancelled" the one on screen and left it on a spinner for good.
  const generation = useRef(0);
  const [, force] = useState(0);

  const detail = useFeatureQuery(["documents","imaging_viewer"], {
    queryKey: ["collection", familyId, collectionId],
    queryFn: ({ signal }) => api.getCollection(familyId, collectionId, signal),
    enabled: open,
  });
  // Hide non-image index/sidecar files (e.g. a DICOMDIR) that ride along in scan
  // folders — they have no pixels and aren't viewable slices.
  const docs = (detail.data?.documents ?? []).filter((d) => isFileServable(d.scan_status, d.file_available) && isViewableImageSlice(d.filename));
  // "No answer" is not "no images": a failed read must never say the collection is empty.
  const collectionPending = !detail.data && detail.isFetching;
  const collectionFailed = !detail.data && detail.isError && !detail.isFetching;

  useEffect(() => {
    setIndex(0);
    generation.current += 1;
    for (const url of cache.current.values()) if (url.startsWith("blob:")) URL.revokeObjectURL(url);
    cache.current.clear();
    reasons.current.clear();
    inflight.current.clear();
    failed.current.clear();
    return () => {
      generation.current += 1;
      for (const url of cache.current.values()) if (url.startsWith("blob:")) URL.revokeObjectURL(url);
      cache.current.clear();
    };
  }, [open, familyId, collectionId, gate.assertCurrent]);

  // Render the current slice and its neighbours on demand.
  useEffect(() => {
    if (!open || !gate.allowed || gate.scopeKey[3] !== familyId || docs.length === 0) return;
    const renderOne = async (i: number) => {
      const doc = docs[i];
      if (!doc || cache.current.has(doc.id) || inflight.current.has(doc.id)) return;
      if (failed.current.has(doc.id)) return; // waits for "Try again", never re-fetched per render
      const gen = generation.current;
      const fresh = () => {
        try { gate.assertCurrent(); return gen === generation.current; } catch { return false; }
      };
      inflight.current.add(doc.id);
      try {
        const blob = await gate.guardRead(() => api.downloadDocument(familyId, doc.id, gate.signal))();
        const safety = await classifyBlob(doc.filename, doc.content_type, blob);
        if (!fresh()) return;
        if (safety.previewKind !== "dicom") {
          cache.current.set(doc.id, "");
          reasons.current.set(doc.id, UNSUPPORTED_PREVIEW_COPY);
          return;
        }
        const buf = await blob.arrayBuffer();
        // The rasteriser and describeDicom answer null / a label rather than throwing, so only
        // a download that never arrived reaches the catch below.
        const png = await renderDicomToPng(buf);
        const reason = png ? null : await describeDicom(buf);
        if (fresh()) {
          cache.current.set(doc.id, png ?? "");
          if (reason) reasons.current.set(doc.id, reason);
        }
      } catch {
        if (fresh()) failed.current.add(doc.id);
      } finally {
        if (fresh()) {
          inflight.current.delete(doc.id);
          force((n) => n + 1);
        }
      }
    };
    for (const i of [index, index + 1, index - 1]) if (i >= 0 && i < docs.length) renderOne(i);
  }, [open, index, docs, familyId, gate.allowed, gate.assertCurrent, gate.scopeKey, gate.signal]);

  const current = docs[index];
  const state: SliceState = !current
    ? "loading"
    : failed.current.has(current.id)
      ? "failed"
      : !cache.current.has(current.id)
        ? "loading"
        : cache.current.get(current.id)
          ? "ready"
          : "unsupported";
  const url = current ? cache.current.get(current.id) || "" : "";

  // Clears every failed slice, not just this one: when the link is back the neighbours load
  // again too (the render effect re-runs on this re-render), rather than each needing a tap.
  const retrySlices = () => {
    failed.current.clear();
    force((n) => n + 1);
  };

  const go = (delta: number) =>
    setIndex((i) => Math.min(docs.length - 1, Math.max(0, i + delta)));

  const download = async (doc: DocumentMeta) => {
    const gen = generation.current;
    try {
      const blob = await api.downloadDocument(familyId, doc.id);
      if (gen !== generation.current) return;
      await downloadSafeFile(doc.id, doc.filename, doc.content_type, blob, () => gen === generation.current);
    } catch { toast.error("Download failed"); }
  };

  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogTrigger asChild>{trigger}</DialogTrigger>
      <DialogContent className="flex max-w-4xl flex-col overflow-hidden">
        <DialogHeader>
          <DialogTitle className="truncate pr-8">{name}</DialogTitle>
          {!collectionFailed && (
            <p className="text-sm text-muted-foreground">
              {collectionPending
                ? "Loading…"
                : `${docs.length} image${docs.length === 1 ? "" : "s"}`}
            </p>
          )}
        </DialogHeader>

        {collectionPending ? (
          <div className="flex h-80 items-center justify-center">
            <Spinner className="size-6" />
          </div>
        ) : collectionFailed ? (
          <div className="py-12 text-center">
            <p role="alert" className="text-sm text-muted-foreground">
              Couldn’t load this collection.
            </p>
            <Button variant="outline" size="sm" className="mt-3" onClick={() => void detail.refetch().catch(() => {})}>
              Try again
            </Button>
          </div>
        ) : docs.length === 0 ? (
          <p className="py-12 text-center text-sm text-muted-foreground">This collection is empty.</p>
        ) : (
          <div className="space-y-3">
            <div
              className="flex h-[60vh] items-center justify-center rounded-md bg-black"
              onWheel={(e) => {
                e.preventDefault();
                go(e.deltaY > 0 ? 1 : -1);
              }}
            >
              {state === "loading" ? (
                <Spinner className="size-6 text-white" />
              ) : state === "ready" ? (
                <img src={url} alt={current ? documentName(current) : undefined} className="max-h-full max-w-full" />
              ) : state === "failed" ? (
                <div className="px-6 text-center text-sm text-muted-foreground">
                  <p role="alert">Couldn’t load this slice.</p>
                  <Button variant="outline" size="sm" className="mt-3" onClick={retrySlices}>
                    Try again
                  </Button>
                </div>
              ) : (
                <div className="px-6 text-center text-sm text-muted-foreground">
                  <p>This slice can’t be previewed in the browser</p>
                  <p className="mt-1 text-xs">
                    {(current && reasons.current.get(current.id)) || "Unsupported DICOM."} You can
                    download it instead.
                  </p>
                  {current && (
                    <Button
                      variant="outline"
                      size="sm"
                      className="mt-3"
                      onClick={() => download(current)}
                    >
                      <Download /> Download slice
                    </Button>
                  )}
                </div>
              )}
            </div>

            <div className="flex items-center gap-3">
              <Button variant="ghost" size="icon" aria-label="Previous slice" onClick={() => go(-1)} disabled={index === 0}>
                <ChevronLeft />
              </Button>
              <input
                type="range"
                min={0}
                max={docs.length - 1}
                value={index}
                onChange={(e) => setIndex(Number(e.target.value))}
                className="flex-1 accent-primary"
                aria-label="Slice"
              />
              <Button
                variant="ghost"
                size="icon"
                aria-label="Next slice"
                onClick={() => go(1)}
                disabled={index === docs.length - 1}
              >
                <ChevronRight />
              </Button>
              <span className="w-20 shrink-0 text-right text-sm tabular-nums text-muted-foreground">
                {index + 1} / {docs.length}
              </span>
            </div>
            <p className="truncate text-center text-xs text-muted-foreground">{current && documentName(current)}</p>
          </div>
        )}
      </DialogContent>
    </Dialog>
  );
}
