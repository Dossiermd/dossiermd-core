/**
 * Draws DICOM files off the main thread so a page stays responsive while scan slices load. The
 * file arrives from the same page and only the drawn image goes back; nothing is kept.
 */
import "dicom-parser"; // loaded with the worker, so "ready" below means nothing is left to fetch
import { renderDicomToPng } from "../lib/dicom";

const scope = globalThis as unknown as {
  onmessage: ((ev: MessageEvent<Blob>) => void) | null;
  postMessage: (message: Blob | null | "ready") => void;
};

scope.onmessage = ({ data: file }) => {
  file.arrayBuffer().then(renderDicomToPng).then(
    (image) => scope.postMessage(image),
    () => scope.postMessage(null),
  );
};
scope.postMessage("ready");
