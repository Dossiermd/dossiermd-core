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
import { withAbortSignals } from "@/lib/abortSignals";
import { describeDicom, isViewableImageSlice } from "@/lib/dicom";
import { renderDicom } from "@/lib/dicomRender";
import { classifyBlob, UNSUPPORTED_PREVIEW_COPY } from "@/lib/fileSafety";
import { isFileServable } from "@/lib/fileScan";
import { downloadSafeFile } from "@/lib/utils";
import type { DocumentMeta } from "@/lib/types";
import { documentName } from "@/lib/documents";

type SliceState = "loading" | "ready" | "unsupported" | "failed";

const SLICES_AHEAD = 8;
const SLICES_BEHIND = 2;
const LOADS_AT_ONCE = 3;
const MAX_CACHED_SLICES = 40;

/**
 * Scrollable DICOM series viewer — moves through a collection's slices with a
 * slider / arrows / mouse wheel. Slices load a few at a time, ahead of the scroll
 * direction, and are drawn in a web worker (`lib/dicomRender.ts`); compressed/multi-frame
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
  // doc id -> cancels its load. A load writes back only while it is still the one listed here,
  // never on the render effect's cleanup: that effect re-runs on every render (`docs` is a
  // fresh array each time), so a neighbour landing first would cancel the slice on screen.
  const inflight = useRef<Map<string, AbortController>>(new Map());
  const scroll = useRef({ index: 0, direction: 1 });
  // Slices whose download failed. Kept apart from `cache` so a dropped connection is never
  // reported as "Unsupported DICOM", and never cached for good: "Try again" and scrolling clear them.
  const failed = useRef<Set<string>>(new Set());
  // Bumped each time the dialog opens on a collection. "Download slice" saves the file only in
  // the generation that started it.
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
    const drop = () => {
      generation.current += 1;
      for (const load of inflight.current.values()) load.abort();
      inflight.current.clear();
      for (const url of cache.current.values()) if (url) URL.revokeObjectURL(url);
      cache.current.clear();
      reasons.current.clear();
      failed.current.clear();
    };
    setIndex(0);
    drop();
    return drop;
  }, [open, familyId, collectionId, gate.assertCurrent]);

  // Load the slice on screen, then the ones the person is scrolling towards, then a few behind.
  useEffect(() => {
    if (!open || !gate.allowed || gate.scopeKey[3] !== familyId || docs.length === 0) return;
    const last = scroll.current;
    const direction = index === 0 ? 1 : index === docs.length - 1 ? -1
      : index === last.index ? last.direction : Math.sign(index - last.index);
    scroll.current = { index, direction };
    // Moving on tries failed slices again: a brief drop must not mark slices not yet reached.
    if (index !== last.index && failed.current.size > 0) {
      failed.current.clear();
      force((n) => n + 1); // the spinner, not the old error, while it loads again
    }
    const wanted = [docs[index]];
    for (let i = 1; i <= SLICES_AHEAD; i++) wanted.push(docs[index + i * direction]);
    for (let i = 1; i <= SLICES_BEHIND; i++) wanted.push(docs[index - i * direction]);

    for (const [id, load] of inflight.current) {
      if (wanted.some((doc) => doc?.id === id)) continue;
      load.abort();
      inflight.current.delete(id);
    }
    // Only drawn images take memory; the slices we can't show stay known.
    const images = [...cache.current.keys()].filter((id) => cache.current.get(id));
    if (images.length > MAX_CACHED_SLICES) {
      const distance = new Map(docs.map((doc, i) => [doc.id, Math.abs(i - index)]));
      const furthest = images
        .sort((a, b) => (distance.get(b) ?? Infinity) - (distance.get(a) ?? Infinity));
      for (const id of furthest.slice(0, images.length - MAX_CACHED_SLICES)) {
        URL.revokeObjectURL(cache.current.get(id)!);
        cache.current.delete(id);
      }
    }

    const load = async (doc: DocumentMeta) => {
      const controller = new AbortController();
      const gen = generation.current;
      const fresh = () => {
        try { gate.assertCurrent(); return !controller.signal.aborted; } catch { return false; }
      };
      inflight.current.set(doc.id, controller);
      try {
        const blob = await gate.guardRead(() => withAbortSignals([controller.signal, gate.signal],
          (signal) => api.downloadDocument(familyId, doc.id, signal)))();
        const safety = await classifyBlob(doc.filename, doc.content_type, blob);
        if (!fresh()) return;
        let image: Blob | null = null;
        if (safety.previewKind === "dicom") {
          try {
            image = await renderDicom(blob, controller.signal);
          } catch {
            // A file whose drawing gets stuck is one we can't show, not a failed download. Kept
            // even when scrolled past, so coming back doesn't draw it again.
            if (generation.current === gen) {
              cache.current.set(doc.id, "");
              reasons.current.set(doc.id, UNSUPPORTED_PREVIEW_COPY);
              // The person may have come back to it meanwhile, which loads it a second time.
              inflight.current.get(doc.id)?.abort();
              inflight.current.delete(doc.id);
              force((n) => n + 1);
            }
            return;
          }
        }
        if (!fresh()) return;
        const reason = image ? null
          : safety.previewKind === "dicom" ? await describeDicom(await blob.arrayBuffer()) : UNSUPPORTED_PREVIEW_COPY;
        if (!fresh()) return;
        cache.current.set(doc.id, image ? URL.createObjectURL(image) : "");
        if (reason) reasons.current.set(doc.id, reason);
      } catch {
        if (fresh()) failed.current.add(doc.id);
      } finally {
        if (fresh()) {
          inflight.current.delete(doc.id);
          force((n) => n + 1); // re-runs this effect, which starts the next load
        }
      }
    };
    for (const doc of wanted) {
      if (!doc || cache.current.has(doc.id) || inflight.current.has(doc.id)) continue;
      if (failed.current.has(doc.id)) continue; // waits for "Try again" or a scroll, never re-fetched per render
      // The slice on screen downloads at once, whatever is being loaded ahead of it.
      if (doc !== docs[index] && inflight.current.size >= LOADS_AT_ONCE) break;
      void load(doc);
    }
  }, [open, index, docs, familyId, gate.allowed, gate.assertCurrent, gate.scopeKey, gate.signal, gate.guardRead]);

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
