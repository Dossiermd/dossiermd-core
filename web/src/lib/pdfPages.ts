/**
 * Opens a PDF so its pages can be painted on canvases (components/PdfPages.tsx). Browsers refuse
 * to show a PDF in a sandboxed frame, and one outside a sandbox could run the file's own actions.
 * pdf.js only paints here: no scripts, links, forms or attachments. Load this file with import():
 * it is large, and only a PDF needs it.
 */
import { getDocument, PDFWorker, type PDFDocumentProxy } from "pdfjs-dist/legacy/build/pdf.mjs";

// Fonts a PDF names without carrying, tables for Asian text, and decoders for scanned pages.
// All come from our own origin; the browser fetches one only when a file needs it.
const DATA_URLS = import.meta.glob<string>(
  [
    "/node_modules/pdfjs-dist/standard_fonts/*.{pfb,ttf}",
    "/node_modules/pdfjs-dist/cmaps/*.bcmap",
    "/node_modules/pdfjs-dist/wasm/{jbig2,openjpeg,qcms_bg}.wasm",
  ],
  { query: "?url&no-inline", import: "default", eager: true },
);
const urlByName = new Map(Object.entries(DATA_URLS).map(([path, url]) => [path.split("/").pop(), url]));

class OwnOriginData {
  async fetch({ filename }: { filename: string }): Promise<Uint8Array> {
    const url = urlByName.get(filename);
    const response = url ? await fetch(url) : null;
    if (!response?.ok) throw new Error(`No PDF data file ${filename}`);
    return new Uint8Array(await response.arrayBuffer());
  }
}

/** A page is painted no larger than this: more pixels cost too much memory, and a browser shows
 *  nothing on a canvas with a longer side. */
export const MAX_PIXELS = 16_000_000;
export const MAX_SIDE = 16_384;

/** The reader itself didn't load, so the file may be fine and is worth another try. */
export class PdfReaderUnavailable extends Error {}

export interface OpenPdf {
  pdf: PDFDocumentProxy;
  close: () => void;
}

/** Rejects for a file that can't be read, such as a damaged or password-protected one. */
export async function openPdf(file: Blob): Promise<OpenPdf> {
  const data = new Uint8Array(await file.arrayBuffer());
  const port = new Worker(new URL("../workers/pdfWorker.ts", import.meta.url), { type: "module" });
  const failed = new Promise<never>((_, reject) => {
    port.onerror = () => reject(new PdfReaderUnavailable());
  });
  const worker = PDFWorker.create({ port });
  const close = () => {
    worker.destroy();
    port.terminate();
  };
  try {
    const opening = getDocument({
      data,
      worker,
      useWorkerFetch: false,
      BinaryDataFactory: OwnOriginData,
      disableFontFace: true, // draw letters as shapes, so a file's fonts never reach the browser
      enableXfa: false,
      verbosity: 0, // its warnings can quote the file
    });
    return { pdf: await Promise.race([opening.promise, failed]), close };
  } catch (error) {
    close();
    throw error;
  }
}
