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

// Far longer than any capped image takes, so one stuck file can't hold up every later one. It
// counts only once the worker has loaded: a slow connection is not a stuck file.
// Counted in one-second ticks, so time the device spends asleep isn't taken for drawing.
const DRAW_LIMIT_SECONDS = 30;

// undefined = not started yet, null = this browser can't run it.
let worker: Worker | null | undefined;
let ready = false;
let drawing: Job | null = null;
let queue: Job[] = [];
let timer: ReturnType<typeof setInterval> | undefined;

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
    if (ready) startTimer(job);
  }
}

function startTimer(job: Job) {
  let seconds = 0;
  timer = setInterval(() => {
    if (++seconds < DRAW_LIMIT_SECONDS) return;
    clearInterval(timer);
    worker?.terminate();
    drawing = null;
    job.reject(new Error("Drawing the scan took too long"));
    worker = startWorker();
    if (worker) setTimeout(drawNext); // after the caller has dropped a second try of this file
    else drawRestInPage();
  }, 1000);
}

function drawRestInPage() {
  for (const job of drawing ? [drawing, ...queue] : queue) {
    job.resolve(job.signal?.aborted ? null : renderInPage(job.file));
  }
  drawing = null;
  queue = [];
}

function startWorker(): Worker | null {
  if (typeof Worker !== "function" || typeof OffscreenCanvas !== "function") return null;
  ready = false;
  try {
    const started = new Worker(new URL("../workers/dicomWorker.ts", import.meta.url), { type: "module" });
    started.onmessage = (ev: MessageEvent<Blob | null | "ready">) => {
      if (ev.data === "ready") {
        ready = true;
        if (drawing) startTimer(drawing);
        return;
      }
      clearInterval(timer);
      drawing?.resolve(ev.data);
      drawing = null;
      drawNext();
    };
    // The worker answers null for a file it can't draw, so an error means it could not run at all.
    started.onerror = () => {
      clearInterval(timer);
      started.terminate();
      worker = null;
      drawRestInPage();
    };
    return started;
  } catch {
    return null;
  }
}

/**
 * The image to show, or null when this file can't be drawn here (offer the download instead).
 * `signal` drops a file that is still waiting its turn; it then answers null too. Rejects when
 * drawing gets stuck; the file would get stuck again, so don't retry it or parse it in the page.
 */
export function renderDicom(file: Blob, signal?: AbortSignal): Promise<Blob | null> {
  if (worker === undefined) worker = startWorker();
  if (!worker) return renderInPage(file);
  return new Promise((resolve, reject) => {
    queue.push({ file, signal, resolve, reject });
    drawNext();
  });
}
