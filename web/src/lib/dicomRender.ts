/**
 * Draws DICOM files (`lib/dicom.ts`) one at a time in one shared web worker, or in the page when
 * the browser can't do that. A blob is handed over by reference, so neither thread copies the file.
 */
import { renderDicomToPng } from "./dicom";

interface Job {
  file: Blob;
  signal?: AbortSignal;
  resolve: (image: Blob | null | Promise<Blob | null>) => void;
  reject: (error: Error) => void;
}

// Far longer than any capped image takes, so one stuck file can't hold up every later one.
const DRAW_TIMEOUT_MS = 30_000;

// undefined = not started yet, null = this browser can't run it.
let worker: Worker | null | undefined;
let drawing: Job | null = null;
let queue: Job[] = [];
let timer: ReturnType<typeof setTimeout> | undefined;

const renderInPage = async (file: Blob) => renderDicomToPng(await file.arrayBuffer());

function drawNext() {
  while (worker && !drawing && queue.length > 0) {
    const job = queue.shift()!;
    if (job.signal?.aborted) {
      job.resolve(null);
      continue;
    }
    drawing = job;
    worker.postMessage(job.file);
    timer = setTimeout(() => {
      worker?.terminate();
      worker = startWorker();
      drawing = null;
      job.reject(new Error("Drawing the scan took too long"));
      drawNext();
    }, DRAW_TIMEOUT_MS);
  }
}

function startWorker(): Worker | null {
  if (typeof Worker !== "function" || typeof OffscreenCanvas !== "function") return null;
  try {
    const started = new Worker(new URL("../workers/dicomWorker.ts", import.meta.url), { type: "module" });
    started.onmessage = (ev: MessageEvent<Blob | null>) => {
      clearTimeout(timer);
      drawing?.resolve(ev.data);
      drawing = null;
      drawNext();
    };
    // The worker answers null for a file it can't draw, so an error means it could not run at all.
    started.onerror = () => {
      clearTimeout(timer);
      started.terminate();
      worker = null;
      for (const job of drawing ? [drawing, ...queue] : queue) {
        job.resolve(job.signal?.aborted ? null : renderInPage(job.file));
      }
      drawing = null;
      queue = [];
    };
    return started;
  } catch {
    return null;
  }
}

/**
 * The image to show, or null when this file can't be drawn here (offer the download instead).
 * `signal` drops a file that is still waiting its turn; it then answers null too. Rejects when
 * drawing gets stuck, which trying again may fix.
 */
export function renderDicom(file: Blob, signal?: AbortSignal): Promise<Blob | null> {
  if (worker === undefined) worker = startWorker();
  if (!worker) return renderInPage(file);
  return new Promise((resolve, reject) => {
    queue.push({ file, signal, resolve, reject });
    drawNext();
  });
}
