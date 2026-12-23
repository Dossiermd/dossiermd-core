/**
 * DICOM → displayable image, in-browser, dependency-light.
 * TWIN: Android `ui/DicomDecoder.kt` ↔ iOS `UI/DicomDecoder.swift`; keep the 8192-pixel
 * dimension cap, 4,000,000-pixel frame cap, pixel-byte checks, the encapsulated-JPEG
 * frame-header size match (`jpegFrameSize`) and the refused JPEGs identical.
 *
 * Handles the two common **uncompressed** transfer syntaxes (Implicit/Explicit VR
 * Little Endian, + deflated) by rasterising pixel data to a PNG with auto
 * window/level, and **browser-native encapsulated JPEG** (baseline/extended) by
 * handing the JPEG fragment straight to an <img>. Other compressed syntaxes
 * (JPEG 2000, JPEG-LS, lossless JPEG, RLE) need a codec (cornerstone) — for those
 * `renderDicomToPng` returns null and the caller falls back to download.
 * `describeDicom` names the transfer syntax so the UI can explain *why*.
 * Pages call it through `lib/dicomRender.ts`, which runs it in a web worker.
 * dicom-parser is dynamically imported so it stays out of the main bundle.
 */
const UNCOMPRESSED = new Set([
  "1.2.840.10008.1.2", // Implicit VR Little Endian
  "1.2.840.10008.1.2.1", // Explicit VR Little Endian
  "1.2.840.10008.1.2.1.99", // Deflated Explicit VR LE (zlib) — parser inflates
]);

// Encapsulated JPEG the browser can decode itself (just wrap the fragment as a
// JPEG blob). Lossless JPEG (.57/.70) and JPEG-LS/2000 are NOT browser-decodable.
const NATIVE_JPEG = new Set([
  "1.2.840.10008.1.2.4.50", // JPEG Baseline (8-bit lossy)
  "1.2.840.10008.1.2.4.51", // JPEG Extended (12-bit lossy)
]);

const MAX_DICOM_DIMENSION = 8192;
const MAX_DICOM_PIXELS = 4_000_000;

function boundedPixelCount(rows: number | undefined, cols: number | undefined): number | null {
  if (!rows || !cols || rows > MAX_DICOM_DIMENSION || cols > MAX_DICOM_DIMENSION) return null;
  const count = rows * cols;
  return Number.isSafeInteger(count) && count <= MAX_DICOM_PIXELS ? count : null;
}

function bytesPerPixel(samples: number, bits: number): number | null {
  if (samples === 1 && (bits === 8 || bits === 16)) return bits / 8;
  if (samples === 3 && bits === 8) return 3;
  return null;
}

function hasPixelBytes(
  byteLength: number,
  element: { dataOffset: number; length: number },
  pixelCount: number,
  pixelBytes: number,
): boolean {
  const expected = pixelCount * pixelBytes;
  const end = element.dataOffset + element.length;
  return Number.isSafeInteger(expected) && Number.isSafeInteger(end) && element.dataOffset >= 0 &&
    element.length >= expected && end <= byteLength;
}

/**
 * Rows × columns from a JPEG's first frame header (SOFn), walking marker segments by their
 * lengths from SOI the way libjpeg does; null when no frame header precedes the scan, or the
 * stream is malformed or cut short. TWIN: Android `DicomDecoder.jpegFrameSize` ↔ iOS
 * `DicomDecoder.jpegFrameSize`. Also reads the bits per sample, and whether the header says
 * how colours are stored: YCbCr (a JFIF segment, or an Adobe one with a transform) or RGB (an
 * Adobe one without, or components named R, G and B), and never both, which browsers draw wrongly.
 */
export function jpegFrameSize(jpeg: Uint8Array): { rows: number; cols: number; bits: number; statesColours: boolean } | null {
  if (jpeg.length < 4 || jpeg[0] !== 0xff || jpeg[1] !== 0xd8) return null;
  let pos = 2;
  let ycc = false;
  let rgb = false;
  const text = (from: number, to: number) => String.fromCharCode(...jpeg.subarray(from, to));
  while (pos < jpeg.length) {
    if (jpeg[pos] !== 0xff) return null;
    while (pos < jpeg.length && jpeg[pos] === 0xff) pos++; // fill bytes
    if (pos >= jpeg.length) return null;
    const marker = jpeg[pos++];
    if (marker === 0x01 || (marker >= 0xd0 && marker <= 0xd7)) continue; // standalone, no length
    if (marker === 0xd8 || marker === 0xd9 || marker === 0xda) return null; // SOI again / EOI / scan first
    if (pos + 2 > jpeg.length) return null;
    const length = (jpeg[pos] << 8) | jpeg[pos + 1];
    if (length < 2 || pos + length > jpeg.length) return null;
    if (marker >= 0xc0 && marker <= 0xcf && marker !== 0xc4 && marker !== 0xc8 && marker !== 0xcc) {
      if (length < 8) return null;
      if (length >= 17 && text(pos + 8, pos + 9) + text(pos + 11, pos + 12) + text(pos + 14, pos + 15) === "RGB") rgb = true;
      return {
        rows: (jpeg[pos + 3] << 8) | jpeg[pos + 4],
        cols: (jpeg[pos + 5] << 8) | jpeg[pos + 6],
        bits: jpeg[pos + 2],
        statesColours: ycc !== rgb,
      };
    }
    if (marker === 0xe0 && length >= 16 && text(pos + 2, pos + 7) === "JFIF\0") ycc = true;
    if (marker === 0xee && length >= 14 && text(pos + 2, pos + 7) === "Adobe") {
      if (jpeg[pos + 13]) ycc = true;
      else rgb = true;
    }
    pos += length;
  }
  return null;
}

const TS_LABELS: Record<string, string> = {
  "1.2.840.10008.1.2": "Implicit VR Little Endian",
  "1.2.840.10008.1.2.1": "Explicit VR Little Endian",
  "1.2.840.10008.1.2.1.99": "Deflated Explicit VR LE",
  "1.2.840.10008.1.2.2": "Explicit VR Big Endian",
  "1.2.840.10008.1.2.4.50": "JPEG Baseline",
  "1.2.840.10008.1.2.4.51": "JPEG Extended",
  "1.2.840.10008.1.2.4.57": "JPEG Lossless",
  "1.2.840.10008.1.2.4.70": "JPEG Lossless (SV1)",
  "1.2.840.10008.1.2.4.80": "JPEG-LS Lossless",
  "1.2.840.10008.1.2.4.81": "JPEG-LS Near-lossless",
  "1.2.840.10008.1.2.4.90": "JPEG 2000 (lossless)",
  "1.2.840.10008.1.2.4.91": "JPEG 2000",
  "1.2.840.10008.1.2.5": "RLE Lossless",
};

// Index/sidecar files bundled in scan folders/CDs that aren't viewable images.
const NON_IMAGE_SIDECARS = new Set(["dicomdir", "readme", "readme.txt", "version", "lockfile"]);

/** Whether a filename is a real image slice (not a DICOMDIR/readme/etc. sidecar). */
export function isViewableImageSlice(filename: string): boolean {
  const base = filename.split(/[/\\]/).pop()?.toLowerCase() ?? "";
  return !NON_IMAGE_SIDECARS.has(base);
}

/**
 * Why a slice couldn't be previewed — a self-contained message. For compressed
 * syntaxes it says so; for *uncompressed* ones that still failed it reports the
 * key image headers (dims/samples/bits/pixel-data) so the exact unsupported case
 * is visible. Also logs the full header to the console for debugging.
 */
export async function describeDicom(buffer: ArrayBuffer): Promise<string> {
  try {
    const dicomParser = await import("dicom-parser");
    const ds = dicomParser.parseDicom(new Uint8Array(buffer));
    const ts = ds.string("x00020010") ?? "1.2.840.10008.1.2";
    const label = TS_LABELS[ts] ?? `transfer syntax ${ts}`;
    const compressed = !UNCOMPRESSED.has(ts);
    const rows = ds.uint16("x00280010");
    const cols = ds.uint16("x00280011");
    const samples = ds.uint16("x00280002");
    const bits = ds.uint16("x00280100");
    const photometric = ds.string("x00280004");
    const el = ds.elements.x7fe00010;
    // eslint-disable-next-line no-console
    console.warn("DICOM preview failed", {
      transferSyntax: ts,
      label,
      rows,
      cols,
      samplesPerPixel: samples,
      bitsAllocated: bits,
      photometric,
      hasPixelData: !!el,
      pixelDataLength: el?.length,
    });
    if (compressed && !NATIVE_JPEG.has(ts)) {
      return `${label} — compressed format we can't decode in-browser yet`;
    }
    return `${label} · ${cols ?? "?"}×${rows ?? "?"} · ${samples ?? "?"} sample(s) · ${bits ?? "?"}-bit · ${photometric ?? "?"} · ${el ? `${el.length}B pixels` : "no pixel data"}`;
  } catch {
    return "unreadable DICOM file";
  }
}

/** The image as a blob for an <img>: a PNG, or the file's own JPEG. Runs in a page or a worker. */
export async function renderDicomToPng(buffer: ArrayBuffer): Promise<Blob | null> {
  try {
    const dicomParser = await import("dicom-parser");
    const byteArray = new Uint8Array(buffer);
    const ds = dicomParser.parseDicom(byteArray);

    const transferSyntax = ds.string("x00020010") ?? "1.2.840.10008.1.2";
    const el = ds.elements.x7fe00010;
    const rows = ds.uint16("x00280010");
    const cols = ds.uint16("x00280011");
    const count = boundedPixelCount(rows, cols);
    if (!rows || !cols || count === null || !el) return null;

    // Browser-native JPEG: hand the encapsulated frame straight to an <img> — only when the
    // JPEG's own frame header states exactly the (capped) Rows × Columns, since an embedded
    // JPEG declares its own size and could otherwise smuggle a decompression bomb past the cap.
    if (NATIVE_JPEG.has(transferSyntax) && el) {
      try {
        // A list of fragments cut off before its closing delimiter would show part of an image.
        const end = el.dataOffset + el.length;
        if (byteArray.subarray(end - 8, end - 4).join() !== "254,255,221,224") return null;
        // An empty Basic Offset Table is common for a single image: all fragments are that image.
        const oneImage = !el.basicOffsetTable?.length && (ds.intString("x00280008") ?? 1) === 1;
        const frame = oneImage
          ? dicomParser.readEncapsulatedPixelDataFromFragments(ds, el, 0, el.fragments?.length)
          : dicomParser.readEncapsulatedImageFrame(ds, el, 0);
        const size = jpegFrameSize(frame);
        if (!size || size.rows !== rows || size.cols !== cols) return null;
        // Browsers decode only 8-bit JPEG, would show MONOCHROME1 as a negative, and guess the
        // colours when the JPEG doesn't state them, wrongly for RGB.
        const colours = ds.string("x00280004");
        if (size.bits !== 8 || colours === "MONOCHROME1" || (colours === "RGB" && !size.statesColours)) return null;
        // .slice() copies into a fresh, plain ArrayBuffer (satisfies BlobPart).
        const jpeg = frame.slice().buffer as ArrayBuffer;
        return new Blob([jpeg], { type: "image/jpeg" });
      } catch {
        return null;
      }
    }
    if (!UNCOMPRESSED.has(transferSyntax)) return null;

    const samples = ds.uint16("x00280002") ?? 1;
    const bits = ds.uint16("x00280100") ?? 16;
    const signed = (ds.uint16("x00280103") ?? 0) === 1;
    const photometric = ds.string("x00280004") ?? "MONOCHROME2";
    const sampleBytes = bytesPerPixel(samples, bits);
    if (sampleBytes === null || !hasPixelBytes(byteArray.length, el, count, sampleBytes)) return null;

    const off = el.dataOffset;
    const raw = buffer.slice(off, off + count * sampleBytes); // copy the first frame → aligned typed arrays

    const canvas = typeof document === "undefined" ? new OffscreenCanvas(cols, rows) : document.createElement("canvas");
    canvas.width = cols;
    canvas.height = rows;
    const ctx = canvas.getContext("2d") as CanvasRenderingContext2D | OffscreenCanvasRenderingContext2D | null;
    if (!ctx) return null;
    const out = ctx.createImageData(cols, rows);
    const n = count;

    if (samples === 3 && bits === 8) {
      const px = new Uint8Array(raw);
      for (let i = 0, j = 0; i < n; i++) {
        out.data[j++] = px[i * 3];
        out.data[j++] = px[i * 3 + 1];
        out.data[j++] = px[i * 3 + 2];
        out.data[j++] = 255;
      }
    } else if (samples === 1) {
      const px =
        bits <= 8 ? new Uint8Array(raw) : signed ? new Int16Array(raw) : new Uint16Array(raw);
      const slope = parseFloat(ds.string("x00281053") ?? "1") || 1;
      const intercept = parseFloat(ds.string("x00281052") ?? "0") || 0;
      let wc = parseFloat((ds.string("x00281050") ?? "").split("\\")[0]);
      let ww = parseFloat((ds.string("x00281051") ?? "").split("\\")[0]);
      if (!ww || Number.isNaN(ww)) {
        let lo = Infinity;
        let hi = -Infinity;
        for (let i = 0; i < px.length; i++) {
          const v = px[i] * slope + intercept;
          if (v < lo) lo = v;
          if (v > hi) hi = v;
        }
        wc = (lo + hi) / 2;
        ww = hi - lo || 1;
      }
      const low = wc - ww / 2;
      for (let i = 0, j = 0; i < n; i++) {
        const v = px[i] * slope + intercept;
        let g = Math.round(((v - low) / ww) * 255);
        g = g < 0 ? 0 : g > 255 ? 255 : g;
        if (photometric === "MONOCHROME1") g = 255 - g;
        out.data[j++] = g;
        out.data[j++] = g;
        out.data[j++] = g;
        out.data[j++] = 255;
      }
    } else {
      return null;
    }

    ctx.putImageData(out, 0, 0);
    if ("convertToBlob" in canvas) return await canvas.convertToBlob({ type: "image/png" });
    return await new Promise((resolve) => canvas.toBlob(resolve, "image/png"));
  } catch {
    return null;
  }
}
