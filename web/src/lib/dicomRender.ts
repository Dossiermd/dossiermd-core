/**
 * Draws a DICOM file (`lib/dicom.ts`) in one shared web worker, or in the page when the browser
 * can't do that. A blob is handed over by reference, so neither thread copies the file.
 */
import { renderDicomToPng } from "./dicom";

// undefined = not started yet, null = this browser can't run it.
let worker: Worker | null | undefined;
let lastId = 0;
const waiting = new Map<number, { file: Blob; resolve: (image: Blob | null | Promise<Blob | null>) => void }>();

const renderInPage = async (file: Blob) => renderDicomToPng(await file.arrayBuffer());

function startWorker(): Worker | null {
  if (typeof Worker !== "function" || typeof OffscreenCanvas !== "function") return null;
  try {
    const started = new Worker(new URL("../workers/dicomWorker.ts", import.meta.url), { type: "module" });
    started.onmessage = (ev: MessageEvent<{ id: number; image: Blob | null }>) => {
      waiting.get(ev.data.id)?.resolve(ev.data.image);
      waiting.delete(ev.data.id);
    };
    // The worker answers null for a file it can't draw, so an error means it could not run at all.
    started.onerror = () => {
      started.terminate();
      worker = null;
      for (const { file, resolve } of waiting.values()) resolve(renderInPage(file));
      waiting.clear();
    };
    return started;
  } catch {
    return null;
  }
}

/** The image to show, or null when this file can't be drawn here (offer the download instead). */
export function renderDicom(file: Blob): Promise<Blob | null> {
  if (worker === undefined) worker = startWorker();
  const running = worker;
  if (!running) return renderInPage(file);
  return new Promise((resolve) => {
    const id = ++lastId;
    waiting.set(id, { file, resolve });
    running.postMessage({ id, file });
  });
}
