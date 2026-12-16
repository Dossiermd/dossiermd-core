import { useFeatureReadGate } from "@/lib/featureFlags";
import { useFeatureQuery } from "@/lib/useFeatureQuery";
import { classifyBlob } from "@/lib/fileSafety";
import { isFileServable } from "@/lib/fileScan";
import type { Types as CSTypes } from "@cornerstonejs/core";
import {
  ChevronLeft,
  ChevronRight,
  Contrast,
  Maximize2,
  Minimize2,
  RotateCw,
  Scan,
  ZoomIn,
  ZoomOut,
} from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { Spinner } from "@/components/ui/feedback";
import { api, LOCAL_PHI_CLEARED_EVENT } from "@/lib/api";
import { isViewableImageSlice } from "@/lib/dicom";
import { cn } from "@/lib/utils";

// Cornerstone3D (the engine behind OHIF) is large and pulls in web workers + WASM
// codecs, so the whole stack is dynamically imported the first time the advanced
// viewer opens — it never touches the main bundle. Initialised once per session.
let initPromise: Promise<void> | null = null;
/** The loaded engine modules, kept so a purge can run without waiting. */
let engineModules: {
  core: typeof import("@cornerstonejs/core");
  dicomImageLoader: typeof import("@cornerstonejs/dicom-image-loader").default;
} | null = null;
let toolsRegistered = false;
let groupSeq = 0;

async function ensureCornerstone() {
  if (!initPromise) {
    initPromise = (async () => {
      const core = await import("@cornerstonejs/core");
      const tools = await import("@cornerstonejs/tools");
      const dicomImageLoader = (await import("@cornerstonejs/dicom-image-loader")).default;
      await core.init();
      // useLegacyMetadataProvider: 5.x's default loader naturalizes metadata and
      // fails to find pixel data for local (dicomfile:) blobs. The legacy provider
      // parses the file's dataset directly, which is what local-file loading needs.
      dicomImageLoader.init({ useLegacyMetadataProvider: true });
      await tools.init();
      engineModules = { core, dicomImageLoader };
    })().catch((err) => {
      // Not cached: the stack arrives as lazy chunks, and one that failed to download
      // (offline, a dropped link) must be fetched again on "Try again" — a remembered
      // rejection kept the viewer broken until the page was reloaded.
      initPromise = null;
      throw err;
    });
  }
  await initPromise;
}

/**
 * Drop every decrypted slice the image loader holds: the registered file blobs, the parsed
 * datasets and the decoded images. The loader keeps them in module memory until told, so the
 * viewer calls this when it closes and the app at every session boundary.
 */
function purgeLoadedDicom(): void {
  if (!engineModules) return;
  try {
    engineModules.dicomImageLoader.wadouri.fileManager.purge();
    engineModules.dicomImageLoader.wadouri.dataSetCacheManager.purge();
    engineModules.core.cache.purgeCache();
  } catch {
    /* best-effort: nothing was loaded */
  }
}

if (typeof window !== "undefined") {
  window.addEventListener(LOCAL_PHI_CLEARED_EVENT, purgeLoadedDicom);
}

/** A small toolbar button (icon + accessible label). */
function ToolButton({
  label,
  onClick,
  active,
  children,
  disabled,
}: {
  label: string;
  onClick: () => void;
  active?: boolean;
  children: React.ReactNode;
  disabled?: boolean;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      aria-label={label}
      aria-pressed={active}
      title={label}
      className={cn(
        "flex size-9 items-center justify-center rounded-md transition-colors disabled:opacity-40 [&_svg]:size-4",
        active ? "bg-primary text-primary-foreground" : "text-white/80 hover:bg-white/15",
      )}
    >
      {children}
    </button>
  );
}

/**
 * Advanced DICOM viewer — embeds Cornerstone3D (OHIF's rendering engine). Mouse:
 * left-drag window/level, right-drag zoom, middle-drag pan, wheel stack-scroll.
 * For touch / no-mouse users, every action is also a toolbar button + a slice
 * slider. Handles compressed transfer syntaxes (JPEG 2000, JPEG-LS, …) via the
 * loader's WASM codecs, fed by our authenticated, encrypted download endpoint.
 */
export function CornerstoneViewer({
  familyId,
  collectionId,
  documentId,
  name,
  trigger,
}: {
  familyId: string;
  collectionId?: string;
  documentId?: string;
  name: string;
  trigger: React.ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const gate = useFeatureReadGate(["documents", "imaging_viewer"], `${familyId}|${collectionId}|${documentId}|${open}`);
  const [status, setStatus] = useState<"idle" | "loading" | "ready" | "error">("idle");
  const [error, setError] = useState<string>("");
  const [loaded, setLoaded] = useState(0); // slices downloaded (progress)
  const [sliceCount, setSliceCount] = useState(0);
  const [sliceIndex, setSliceIndex] = useState(0);
  const [invert, setInvert] = useState(false);
  const [isFullscreen, setIsFullscreen] = useState(false);
  const [attempt, setAttempt] = useState(0); // bumped by "Try again" to re-run the load
  const elementRef = useRef<HTMLDivElement | null>(null);
  const wrapRef = useRef<HTMLDivElement | null>(null);
  const viewportRef = useRef<CSTypes.IStackViewport | null>(null);
  const renderRef = useRef<(() => void) | null>(null);

  const detail = useFeatureQuery(["documents","imaging_viewer"], {
    queryKey: ["collection", familyId, collectionId],
    queryFn: ({ signal }) => api.getCollection(familyId, collectionId!, signal),
    enabled: open && !!collectionId,
  });
  // The load below waits for the slice list; without this a failed list read left the
  // dialog on "Preparing viewer…" for good.
  const collectionFailed =
    !!collectionId && !detail.data && detail.isError && !detail.isFetching;

  // The slice document ids to load, in order (image files only).
  const docIds = collectionId
    ? (detail.data?.documents ?? []).filter((d) => isViewableImageSlice(d.filename)).map((d) => d.id)
    : documentId
      ? [documentId]
      : [];

  // --- viewport controls (also drive touch / keyboard, not just mouse gestures) ---
  const zoomBy = useCallback((factor: number) => {
    const vp = viewportRef.current as unknown as {
      getZoom?: () => number;
      setZoom?: (z: number) => void;
      getCamera: () => { parallelScale?: number };
      setCamera: (c: { parallelScale?: number }) => void;
      render: () => void;
    } | null;
    if (!vp) return;
    try {
      if (typeof vp.getZoom === "function" && typeof vp.setZoom === "function") {
        vp.setZoom(vp.getZoom() * factor);
      } else {
        const cam = vp.getCamera();
        vp.setCamera({ ...cam, parallelScale: (cam.parallelScale ?? 1) / factor });
      }
      vp.render();
    } catch {
      /* ignore */
    }
  }, []);

  const resetView = useCallback(() => {
    const vp = viewportRef.current as unknown as {
      resetCamera: () => void;
      resetProperties?: () => void;
      render: () => void;
    } | null;
    if (!vp) return;
    try {
      vp.resetProperties?.();
      vp.resetCamera();
      vp.render();
      setInvert(false);
    } catch {
      /* ignore */
    }
  }, []);

  const toggleInvert = useCallback(() => {
    const vp = viewportRef.current as unknown as {
      getProperties: () => { invert?: boolean };
      setProperties: (p: { invert: boolean }) => void;
      render: () => void;
    } | null;
    if (!vp) return;
    try {
      const next = !(vp.getProperties().invert ?? false);
      vp.setProperties({ invert: next });
      vp.render();
      setInvert(next);
    } catch {
      /* ignore */
    }
  }, []);

  const rotate = useCallback(() => {
    const vp = viewportRef.current as unknown as {
      getProperties: () => { rotation?: number };
      setProperties: (p: { rotation: number }) => void;
      render: () => void;
    } | null;
    if (!vp) return;
    try {
      const cur = vp.getProperties().rotation ?? 0;
      vp.setProperties({ rotation: (cur + 90) % 360 });
      vp.render();
    } catch {
      /* ignore */
    }
  }, []);

  const goToSlice = useCallback((index: number) => {
    const vp = viewportRef.current;
    if (!vp) return;
    try {
      const clamped = Math.max(0, Math.min((vp.getImageIds?.().length ?? 1) - 1, index));
      vp.setImageIdIndex(clamped);
      setSliceIndex(clamped);
    } catch {
      /* ignore */
    }
  }, []);

  const step = useCallback(
    (delta: number) => {
      const vp = viewportRef.current;
      if (!vp) return;
      const cur = vp.getCurrentImageIdIndex?.() ?? 0;
      goToSlice(cur + delta);
    },
    [goToSlice],
  );

  const toggleFullscreen = useCallback(() => {
    const el = wrapRef.current;
    if (!el) return;
    if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
    else el.requestFullscreen?.().catch(() => {});
  }, []);

  // Keyboard slice navigation while open.
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "ArrowRight" || e.key === "ArrowDown") {
        step(1);
        e.preventDefault();
      } else if (e.key === "ArrowLeft" || e.key === "ArrowUp") {
        step(-1);
        e.preventDefault();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, step]);

  // Track fullscreen state for the toggle icon.
  useEffect(() => {
    const onFs = () => setIsFullscreen(!!document.fullscreenElement);
    document.addEventListener("fullscreenchange", onFs);
    return () => document.removeEventListener("fullscreenchange", onFs);
  }, []);

  useEffect(() => {
    if (!open || !gate.allowed || gate.scopeKey[3] !== familyId) {
      setStatus("idle");
      setLoaded(0);
      setSliceCount(0);
      setSliceIndex(0);
      setInvert(false);
      return;
    }
    if (collectionId && !detail.data) return; // wait for the slice list
    if (docIds.length === 0) {
      setStatus("error");
      setError("No images to display.");
      return;
    }

    let cancelled = false;
    const current = () => {
      try { gate.assertCurrent(); return !cancelled; } catch { return false; }
    };
    const engineId = `mm-engine-${groupSeq}`;
    const viewportId = `mm-viewport-${groupSeq}`;
    const toolGroupId = `mm-tools-${groupSeq}`;
    groupSeq += 1;
    let renderingEngine: CSTypes.IRenderingEngine | null = null;
    let destroyToolGroup: (() => void) | null = null;
    let resizeObserver: ResizeObserver | null = null;
    let detachNewImage: (() => void) | null = null;

    (async () => {
      setStatus("loading");
      setError("");
      setLoaded(0);
      try {
        gate.assertCurrent();
        await ensureCornerstone();
        if (!current()) return;
        const core = await import("@cornerstonejs/core");
        const csTools = await import("@cornerstonejs/tools");
        const dicomImageLoader = (await import("@cornerstonejs/dicom-image-loader")).default;
        const { RenderingEngine, Enums } = core;
        const {
          addTool,
          ToolGroupManager,
          WindowLevelTool,
          ZoomTool,
          PanTool,
          StackScrollTool,
          Enums: csToolsEnums,
        } = csTools;

        if (!current()) return;
        setSliceCount(docIds.length);
        // Download each (decrypted) slice and register it as a wadouri image.
        const imageIds: string[] = [];
        for (const id of docIds) {
          const doc = await gate.guardRead(() => api.getDocument(familyId, id, gate.signal))();
          if (!current()) return;
          if (!isFileServable(doc.scan_status, doc.file_available)) throw new Error("File unavailable");
          const blob = await gate.guardRead(() => api.downloadDocument(familyId, id, gate.signal))();
          if (!current()) return;
          const safety = await classifyBlob(doc.filename, doc.content_type, blob);
          if (safety.previewKind !== "dicom") throw new Error("This file cannot be previewed.");
          if (!current()) return;
          imageIds.push(dicomImageLoader.wadouri.fileManager.add(blob));
          setLoaded(imageIds.length);
        }
        const el = elementRef.current;
        if (!current() || !el) return;

        renderingEngine = new RenderingEngine(engineId);
        renderingEngine.enableElement({
          viewportId,
          type: Enums.ViewportType.STACK,
          element: el as HTMLDivElement,
        });
        const viewport = renderingEngine.getViewport(viewportId) as CSTypes.IStackViewport;
        viewportRef.current = viewport;
        renderRef.current = () => {
          try {
            viewport.render();
          } catch {
            /* ignore */
          }
        };
        await viewport.setStack(imageIds, 0);
        if (!current()) return;
        viewport.render();
        setSliceIndex(0);

        // Keep the slice indicator in sync when the user wheel-scrolls.
        const onNewImage = (evt: Event) => {
          const idx = (evt as CustomEvent).detail?.imageIdIndex;
          if (typeof idx === "number") setSliceIndex(idx);
        };
        el.addEventListener(Enums.Events.STACK_NEW_IMAGE, onNewImage as EventListener);
        detachNewImage = () =>
          el.removeEventListener(Enums.Events.STACK_NEW_IMAGE, onNewImage as EventListener);

        // In a dialog that animates in, the element is often 0×0 when the canvas
        // is created — which renders black. Re-fit once laid out, and on any later
        // resize, so the image actually shows.
        const fit = () => {
          try {
            renderingEngine?.resize(true, false);
          } catch {
            /* ignore transient resize races */
          }
        };
        requestAnimationFrame(() => {
          fit();
          try {
            viewport.resetCamera();
            viewport.render();
          } catch {
            /* ignore */
          }
        });
        resizeObserver = new ResizeObserver(fit);
        resizeObserver.observe(el);

        if (!toolsRegistered) {
          addTool(WindowLevelTool);
          addTool(ZoomTool);
          addTool(PanTool);
          addTool(StackScrollTool);
          toolsRegistered = true;
        }
        const group = ToolGroupManager.createToolGroup(toolGroupId);
        if (group) {
          const { MouseBindings } = csToolsEnums;
          group.addTool(WindowLevelTool.toolName);
          group.addTool(ZoomTool.toolName);
          group.addTool(PanTool.toolName);
          group.addTool(StackScrollTool.toolName);
          group.setToolActive(WindowLevelTool.toolName, {
            bindings: [{ mouseButton: MouseBindings.Primary }],
          });
          group.setToolActive(ZoomTool.toolName, {
            bindings: [{ mouseButton: MouseBindings.Secondary }],
          });
          group.setToolActive(PanTool.toolName, {
            bindings: [{ mouseButton: MouseBindings.Auxiliary }],
          });
          group.setToolActive(StackScrollTool.toolName, {
            bindings: [{ mouseButton: MouseBindings.Wheel }],
          });
          group.addViewport(viewportId, engineId);
          destroyToolGroup = () => ToolGroupManager.destroyToolGroup(toolGroupId);
        }
        if (current()) setStatus("ready");
      } catch (err) {
        if (current()) {
          setStatus("error");
          setError(err instanceof Error ? err.message : "Could not load the viewer.");
        }
      }
    })();

    return () => {
      cancelled = true;
      viewportRef.current = null;
      renderRef.current = null;
      try {
        detachNewImage?.();
        resizeObserver?.disconnect();
        destroyToolGroup?.();
        renderingEngine?.destroy();
      } catch {
        /* best-effort teardown */
      }
      purgeLoadedDicom();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, collectionId, documentId, detail.data, familyId, attempt, gate.allowed, gate.assertCurrent]);

  const ready = status === "ready";
  const multi = sliceCount > 1;

  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogTrigger asChild>{trigger}</DialogTrigger>
      <DialogContent className="flex max-w-[min(96vw,1500px)] flex-col gap-3 overflow-hidden">
        <DialogHeader className="flex-row items-center justify-between gap-3 space-y-0">
          <DialogTitle className="min-w-0 truncate">{name}</DialogTitle>
          {/* Toolbar — works for mouse, touch and keyboard users alike. */}
          <div className="flex shrink-0 items-center gap-1 rounded-lg bg-black/80 p-1">
            <ToolButton label="Zoom out" onClick={() => zoomBy(1 / 1.25)} disabled={!ready}>
              <ZoomOut />
            </ToolButton>
            <ToolButton label="Zoom in" onClick={() => zoomBy(1.25)} disabled={!ready}>
              <ZoomIn />
            </ToolButton>
            <ToolButton label="Invert greyscale" onClick={toggleInvert} active={invert} disabled={!ready}>
              <Contrast />
            </ToolButton>
            <ToolButton label="Rotate 90°" onClick={rotate} disabled={!ready}>
              <RotateCw />
            </ToolButton>
            <ToolButton label="Reset view" onClick={resetView} disabled={!ready}>
              <Scan />
            </ToolButton>
            <ToolButton
              label={isFullscreen ? "Exit fullscreen" : "Fullscreen"}
              onClick={toggleFullscreen}
              disabled={!ready}
            >
              {isFullscreen ? <Minimize2 /> : <Maximize2 />}
            </ToolButton>
          </div>
        </DialogHeader>

        <div ref={wrapRef} className={cn("flex flex-col bg-black", isFullscreen && "h-screen")}>
          <div
            className={cn(
              "relative w-full overflow-hidden",
              isFullscreen ? "min-h-0 flex-1" : "h-[72vh]",
            )}
          >
            {/* Cornerstone renders into this element. */}
            <div
              ref={elementRef}
              className="h-full w-full"
              onContextMenu={(e) => e.preventDefault()}
            />
            {ready && multi && (
              <span className="pointer-events-none absolute left-3 top-3 rounded bg-black/60 px-2 py-0.5 text-xs tabular-nums text-white/90">
                {sliceIndex + 1} / {sliceCount}
              </span>
            )}
            {!ready && (
              <div className="absolute inset-0 flex flex-col items-center justify-center gap-3 text-center text-sm text-white/80">
                {collectionFailed ? (
                  <>
                    <p role="alert" className="max-w-sm px-6">
                      Couldn’t load this study.
                    </p>
                    <Button variant="outline" size="sm" onClick={() => void detail.refetch().catch(() => {})}>
                      Try again
                    </Button>
                  </>
                ) : status === "error" ? (
                  <>
                    <p role="alert" className="max-w-sm px-6">
                      {error || "Couldn’t open the advanced viewer."}
                    </p>
                    {/* A study with no images is an answer, not a failure — nothing to retry. */}
                    {docIds.length > 0 && (
                      <Button variant="outline" size="sm" onClick={() => setAttempt((n) => n + 1)}>
                        Try again
                      </Button>
                    )}
                  </>
                ) : (
                  <>
                    <Spinner className="size-6 text-white" />
                    <p>
                      {sliceCount > 0
                        ? `Loading slice ${loaded} of ${sliceCount}…`
                        : "Preparing viewer…"}
                    </p>
                  </>
                )}
              </div>
            )}
          </div>

          {/* Slice navigation — slider + step buttons, for multi-slice studies. */}
          {ready && multi && (
            <div className="flex items-center gap-3 bg-black/80 px-3 py-2">
              <button
                type="button"
                aria-label="Previous slice"
                onClick={() => step(-1)}
                className="flex size-8 shrink-0 items-center justify-center rounded-md text-white/80 hover:bg-white/15 [&_svg]:size-4"
              >
                <ChevronLeft />
              </button>
              <input
                type="range"
                min={0}
                max={sliceCount - 1}
                value={sliceIndex}
                onChange={(e) => goToSlice(Number(e.target.value))}
                aria-label="Slice"
                className="h-1 flex-1 cursor-pointer accent-primary"
              />
              <button
                type="button"
                aria-label="Next slice"
                onClick={() => step(1)}
                className="flex size-8 shrink-0 items-center justify-center rounded-md text-white/80 hover:bg-white/15 [&_svg]:size-4"
              >
                <ChevronRight />
              </button>
              <span className="w-16 shrink-0 text-right text-xs tabular-nums text-white/70">
                {sliceIndex + 1} / {sliceCount}
              </span>
            </div>
          )}
        </div>

        <p className="text-xs text-muted-foreground">
          Drag to window/level · right-drag to zoom · middle-drag to pan · scroll or ◀ ▶ to move
          through slices.
        </p>
      </DialogContent>
    </Dialog>
  );
}
