/**
 * Draws DICOM files off the main thread so a page stays responsive while scan slices load. The
 * file arrives from the same page and only the drawn image goes back; nothing is kept.
 */
import { renderDicomToPng } from "../lib/dicom";

const scope = globalThis as unknown as {
  onmessage: ((ev: MessageEvent<Blob>) => void) | null;
  postMessage: (image: Blob | null) => void;
};

scope.onmessage = ({ data: file }) => {
  file.arrayBuffer().then(renderDicomToPng).then(
    (image) => scope.postMessage(image),
    () => scope.postMessage(null),
  );
};
