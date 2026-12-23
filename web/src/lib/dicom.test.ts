import { afterEach, describe, expect, it, vi } from "vitest";
import fixture from "../../../tests/fixtures/dicom_jpeg_v1.json";
import { jpegFrameSize, renderDicomToPng } from "./dicom";

const encoder = new TextEncoder();

function u16(value: number): Uint8Array {
  return new Uint8Array([value & 0xff, (value >>> 8) & 0xff]);
}

function u32(value: number): Uint8Array {
  return new Uint8Array([value & 0xff, (value >>> 8) & 0xff, (value >>> 16) & 0xff, (value >>> 24) & 0xff]);
}

function element(group: number, number: number, vr: string, value: Uint8Array): Uint8Array {
  const longValue = ["OB", "OW", "OF", "SQ", "UT", "UN", "OD", "OL", "UC", "UR"].includes(vr);
  const header = new Uint8Array(longValue ? 12 : 8);
  header.set(u16(group), 0); header.set(u16(number), 2); header.set(encoder.encode(vr), 4);
  if (longValue) header.set(u32(value.length), 8);
  else header.set(u16(value.length), 6);
  const bytes = new Uint8Array(header.length + value.length);
  bytes.set(header); bytes.set(value, header.length);
  return bytes;
}

function dicom(rows: number, columns: number, pixels: Uint8Array): ArrayBuffer {
  const preamble = new Uint8Array(132);
  preamble.set(encoder.encode("DICM"), 128);
  const syntax = encoder.encode("1.2.840.10008.1.2.1\0");
  const fields = [
    element(0x0002, 0x0010, "UI", syntax),
    element(0x0028, 0x0002, "US", u16(1)),
    element(0x0028, 0x0004, "CS", encoder.encode("MONOCHROME2 ")),
    element(0x0028, 0x0010, "US", u16(rows)),
    element(0x0028, 0x0011, "US", u16(columns)),
    element(0x0028, 0x0100, "US", u16(8)),
    element(0x7fe0, 0x0010, "OB", pixels),
  ];
  const length = fields.reduce((sum, field) => sum + field.length, preamble.length);
  const bytes = new Uint8Array(length);
  bytes.set(preamble);
  let offset = preamble.length;
  for (const field of fields) { bytes.set(field, offset); offset += field.length; }
  return bytes.buffer as ArrayBuffer;
}

describe("DICOM raster bounds (TWIN: Android ui/DicomDecoder.kt and iOS UI/DicomDecoder.swift)", () => {
  // Same input vectors on both native twins: 1×8193/8194 bytes, 2001×2000/4,002,000 bytes, 2×2/2 bytes.
  afterEach(() => vi.restoreAllMocks());

  it.each([
    { label: "dimension over 8192", rows: 1, columns: 8193, pixels: new Uint8Array(8194) },
    { label: "pixel count over 4000000", rows: 2001, columns: 2000, pixels: new Uint8Array(4_002_000) },
    { label: "truncated in-bounds pixels", rows: 2, columns: 2, pixels: new Uint8Array(2) },
  ])("rejects $label before allocating a raster", async ({ rows, columns, pixels }) => {
    const createImageData = vi.fn(() => ({ data: new Uint8ClampedArray(0) }));
    const context = { createImageData, putImageData: vi.fn() };
    const getContext = vi.spyOn(HTMLCanvasElement.prototype, "getContext")
      .mockReturnValue(context as unknown as CanvasRenderingContext2D);

    await expect(renderDicomToPng(dicom(rows, columns, pixels))).resolves.toBeNull();
    expect(getContext).not.toHaveBeenCalled();
    expect(createImageData).not.toHaveBeenCalled();
  });

  it("sets the brightness from the first image only", async () => {
    const out = { data: new Uint8ClampedArray(8) };
    vi.spyOn(HTMLCanvasElement.prototype, "getContext")
      .mockReturnValue({ createImageData: () => out, putImageData: vi.fn() } as unknown as CanvasRenderingContext2D);
    vi.spyOn(HTMLCanvasElement.prototype, "toBlob").mockImplementation((done) => done(new Blob()));
    const pixels = new Uint8Array([0, 10, 255, 255]); // two 1×2 images
    expect(await renderDicomToPng(dicom(1, 2, pixels))).not.toBeNull();
    expect([out.data[0], out.data[4]]).toEqual([0, 255]);
  });
});

/** SOI, a baseline frame header (one component) and EOI: just enough to state a size. */
function sofJpeg(rows: number, columns: number, bits = 8): Uint8Array {
  return new Uint8Array([0xff, 0xd8, 0xff, 0xc0, 0, 11, bits, rows >> 8, rows & 0xff, columns >> 8, columns & 0xff,
    1, 1, 0x11, 0, 0xff, 0xd9]);
}

function jpegDicom(rows: number, columns: number, jpeg: Uint8Array, 
  { offsetTable = true, frames = 1, pieces = 1, photometric = "MONOCHROME2 " } = {}): ArrayBuffer {
  const preamble = new Uint8Array(132);
  preamble.set(encoder.encode("DICM"), 128);
  const item = (tag: number, value: Uint8Array) => {
    const bytes = new Uint8Array(8 + value.length);
    bytes.set(u16(0xfffe), 0); bytes.set(u16(tag), 2); bytes.set(u32(value.length), 4); bytes.set(value, 8);
    return bytes;
  };
  const padded = jpeg.length % 2 ? Uint8Array.from([...jpeg, 0]) : jpeg;
  const size = Math.ceil(padded.length / pieces / 2) * 2;
  const fragments = Array.from({ length: pieces }, (_, i) => padded.slice(i * size, (i + 1) * size));
  const fields = [
    element(0x0002, 0x0010, "UI", encoder.encode("1.2.840.10008.1.2.4.50")),
    element(0x0028, 0x0002, "US", u16(1)),
    element(0x0028, 0x0004, "CS", encoder.encode(photometric)),
    element(0x0028, 0x0008, "IS", encoder.encode(`${frames} `)),
    element(0x0028, 0x0010, "US", u16(rows)),
    element(0x0028, 0x0011, "US", u16(columns)),
    element(0x0028, 0x0100, "US", u16(8)),
    // Pixel Data, undefined length: the Basic Offset Table, the fragments, the delimiter.
    Uint8Array.from([...u16(0x7fe0), ...u16(0x0010), ...encoder.encode("OB"), 0, 0, 0xff, 0xff, 0xff, 0xff]),
    item(0xe000, offsetTable ? u32(0) : new Uint8Array(0)), ...fragments.map((part) => item(0xe000, part)), Uint8Array.from([...u16(0xfffe), ...u16(0xe0dd), ...u32(0)]),
  ];
  const bytes = new Uint8Array(fields.reduce((sum, field) => sum + field.length, preamble.length));
  bytes.set(preamble);
  let offset = preamble.length;
  for (const field of fields) { bytes.set(field, offset); offset += field.length; }
  return bytes.buffer as ArrayBuffer;
}

describe("encapsulated JPEG size (TWIN: Android ui/DicomDecoder.kt and iOS UI/DicomDecoder.swift)", () => {
  // Same vectors on both native twins: the JPEG's own size must equal the capped Rows × Columns.
  afterEach(() => vi.restoreAllMocks());

  it.each([
    { label: "larger than its header", rows: 1, columns: 1, jpegRows: 8193, jpegColumns: 8193 },
    { label: "disagreeing with its header", rows: 2, columns: 2, jpegRows: 2000, jpegColumns: 2000 },
  ])("refuses a JPEG $label before handing it to the browser", async ({ rows, columns, jpegRows, jpegColumns }) => {
    for (const offsetTable of [true, false]) {
      await expect(renderDicomToPng(jpegDicom(rows, columns, sofJpeg(jpegRows, jpegColumns), { offsetTable }))).resolves.toBeNull();
    }
  });

  it.each([
    { label: "an offset table", options: { offsetTable: true } },
    { label: "an empty offset table", options: { offsetTable: false } },
    { label: "an empty offset table and several fragments", options: { offsetTable: false, pieces: 3 } },
  ])("keeps a JPEG matching its header renderable with $label", async ({ options }) => {
    const image = await renderDicomToPng(jpegDicom(2, 2, sofJpeg(2, 2), options));
    expect(image?.type).toBe("image/jpeg");
    expect(new Uint8Array(await image!.arrayBuffer())).toEqual(Uint8Array.from([...sofJpeg(2, 2), 0]));
  });

  it.each([
    { label: "12-bit", jpeg: sofJpeg(2, 2, 12), photometric: "MONOCHROME2 " },
    { label: "inverted (MONOCHROME1)", jpeg: sofJpeg(2, 2), photometric: "MONOCHROME1 " },
    { label: "RGB without a colour marker", jpeg: sofJpeg(2, 2), photometric: "RGB " },
    {
      label: "RGB with Adobe only in a comment", photometric: "RGB ",
      jpeg: Uint8Array.from([0xff, 0xd8, 0xff, 0xfe, 0, 14, ...encoder.encode("Adobe camera"), ...sofJpeg(2, 2).slice(2)]),
    },
  ])("refuses a JPEG the browser would draw wrongly: $label", async ({ jpeg, photometric }) => {
    for (const offsetTable of [true, false]) {
      await expect(renderDicomToPng(jpegDicom(2, 2, jpeg, { offsetTable, photometric }))).resolves.toBeNull();
    }
  });

  it.each([
    { label: "a JFIF marker", header: [0xff, 0xe0, 0, 16, ...encoder.encode("JFIF\0"), 1, 1, 0, 0, 1, 0, 1, 0, 0], ids: [1, 2, 3] },
    { label: "an Adobe marker", header: [0xff, 0xee, 0, 14, ...encoder.encode("Adobe"), 0, 100, 0, 0, 0, 0, 0], ids: [1, 2, 3] },
    { label: "components named R, G and B", header: [], ids: [0x52, 0x47, 0x42] },
  ])("keeps an RGB JPEG that states its colours by $label", async ({ header, ids }) => {
    const frame = [0xff, 0xc0, 0, 17, 8, 0, 2, 0, 2, 3, ...ids.flatMap((id) => [id, 0x11, 0])];
    const jpeg = Uint8Array.from([0xff, 0xd8, ...header, ...frame, 0xff, 0xd9]);
    expect((await renderDicomToPng(jpegDicom(2, 2, jpeg, { photometric: "RGB " })))?.type).toBe("image/jpeg");
  });

  it("refuses an RGB JPEG that states two kinds of colour, which browsers draw in false colours", async () => {
    const jfif = [0xff, 0xe0, 0, 16, ...encoder.encode("JFIF\0"), 1, 1, 0, 0, 1, 0, 1, 0, 0];
    const adobe = (transform: number) => [0xff, 0xee, 0, 14, ...encoder.encode("Adobe"), 0, 100, 0, 0, 0, 0, transform];
    const rgb = [0x52, 0x47, 0x42];
    for (const [header, ids] of [[jfif, rgb], [[...jfif, ...adobe(0)], [1, 2, 3]], [adobe(1), rgb]]) {
      const frame = [0xff, 0xc0, 0, 17, 8, 0, 2, 0, 2, 3, ...ids.flatMap((id) => [id, 0x11, 0])];
      const jpeg = Uint8Array.from([0xff, 0xd8, ...header, ...frame, 0xff, 0xd9]);
      expect(await renderDicomToPng(jpegDicom(2, 2, jpeg, { photometric: "RGB " }))).toBeNull();
    }
  });

  it("refuses the real files the phones refuse, and draws the ones they draw", async () => {
    for (const { name, dicom: file, pixels } of fixture.cases) {
      if (name === "two images, one fragment each") continue; // the advanced viewer's, as below
      const image = await renderDicomToPng(Uint8Array.from(atob(file), (c) => c.charCodeAt(0)).buffer);
      expect(image !== null, name).toBe(pixels !== null);
    }
  });

  it("leaves several images without an offset table to the advanced viewer", async () => {
    await expect(renderDicomToPng(jpegDicom(2, 2, sofJpeg(2, 2), { offsetTable: false, frames: 2, pieces: 2 }))).resolves.toBeNull();
  });

  it("reads the frame header by walking segments", () => {
    expect(jpegFrameSize(sofJpeg(2, 3))).toMatchObject({ rows: 2, cols: 3 });
    expect(jpegFrameSize(new Uint8Array([0xff, 0xd8, 0xff, 0xd9]))).toBeNull();
    expect(jpegFrameSize(sofJpeg(2, 2).slice(0, 8))).toBeNull();
    // A fake frame header inside an APP0 payload is skipped by its segment length.
    const app0 = [0xff, 0xe0, 0, 10, 0xff, 0xc0, 0, 8, 8, 0x7f, 0x7f, 0x7f];
    expect(jpegFrameSize(Uint8Array.from([0xff, 0xd8, ...app0, ...sofJpeg(2, 2).slice(2)]))).toMatchObject({ rows: 2, cols: 2 });
  });
});
