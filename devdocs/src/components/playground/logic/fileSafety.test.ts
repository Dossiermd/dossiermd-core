/**
 * The file-type widget. Its samples are cases of the shared golden corpus, imported from the
 * fixture, and each is run here through the real classifier from `@/lib`. The sample bytes are
 * checked against the corpus's sample files on disk, and each value the page's prose states is
 * computed here and looked for in the page.
 */
import { existsSync, readFileSync, readdirSync } from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";
import { BINARY_SAFETY, SIGNATURE_BYTES, classifyBlob, classifyFile, fileMetadata, safeFileName } from "@/lib/fileSafety";
import goldens from "../../../../../tests/fixtures/file_safety/goldens.json";
import { SAMPLES, SAMPLE_LABELS, byteCount, declaredType, hexDump, hexToBytes, known, readHead } from "./fileSafetyLab";
import { FILE_SAFETY } from "./fileSafetySources";

const REPO_ROOT = path.resolve(__dirname, "../../../../..");
const CORPUS = path.join(REPO_ROOT, "tests/fixtures/file_safety");
const FILE_ID = "00000000-0000-0000-0000-000000000024";

const sample = (id: string) => {
  const s = SAMPLES.find((x) => x.golden.id === id);
  if (!s) throw new Error(`sample ${id} missing`);
  return s.golden;
};
const classify = (id: string) => {
  const g = sample(id);
  return classifyFile(g.filename, g.declared_type, hexToBytes(g.head_hex));
};

function section(heading: string): string {
  const page = readFileSync(path.join(REPO_ROOT, "devdocs/docs/playground/logic-lab.mdx"), "utf8");
  const start = page.indexOf(`\n## ${heading}\n`);
  expect(start, `section "${heading}"`).toBeGreaterThan(-1);
  const end = page.indexOf("\n## ", start + 1);
  return page.slice(start, end < 0 ? undefined : end);
}

describe("the samples", () => {
  it("are corpus cases, each once", () => {
    expect(SAMPLES).toHaveLength(SAMPLE_LABELS.length);
    expect(new Set(SAMPLES.map((s) => s.golden.id)).size).toBe(SAMPLES.length);
    for (const s of SAMPLES) expect(goldens).toContain(s.golden);
  });

  it("give the corpus's expected verdict through the real classifier", () => {
    for (const { golden: g } of SAMPLES) {
      const result = classifyFile(g.filename, declaredType(g.declared_type ?? ""), hexToBytes(g.head_hex));
      expect([result.contentType, result.suffix, result.previewKind], g.id).toEqual([g.expected_type, g.expected_suffix, g.expected_kind]);
      expect(safeFileName(FILE_ID, result)).toBe(`${FILE_ID}.${g.expected_suffix}`);
    }
  });

  it("start on a file the classifier identifies, so nothing is refused on first load", () => {
    expect(classify(SAMPLES[0].golden.id).previewKind).not.toBe("unsupported");
  });

  it("carry the same bytes as the corpus's sample files", () => {
    const files = new Map(readdirSync(CORPUS).filter((f) => f !== "goldens.json").map((f) => [readFileSync(path.join(CORPUS, f)).toString("hex"), f]));
    // Every sample's bytes are one of the corpus files, so the widget shows real files.
    for (const { golden: g } of SAMPLES) {
      expect(files.has(g.head_hex), `${g.id} bytes match a file in tests/fixtures/file_safety/`).toBe(true);
    }
    expect(files.get(sample("FS01_png").head_hex)).toBe("control.png");
    expect(files.get(sample("FS15_svg_named_png").head_hex)).toBe("active.svg");
    expect(files.get(sample("FS13_html_as_pdf").head_hex)).toBe("active.html");
    expect(files.get(sample("FS21_pdf_openaction_js").head_hex)).toBe("actions.pdf");
  });

  it("have labels that match their bytes", () => {
    const text = (id: string) => Buffer.from(sample(id).head_hex, "hex").toString("latin1");
    expect(text("FS15_svg_named_png")).toMatch(/^<svg[\s\S]*onload=/);
    expect(sample("FS15_svg_named_png").filename).toMatch(/\.png$/);
    expect(text("FS13_html_as_pdf")).toMatch(/^<html><script>/);
    expect(sample("FS13_html_as_pdf").filename).toMatch(/\.pdf$/);
    expect(text("FS23_legacy_conflict")).toMatch(/^%PDF-/);
    expect(sample("FS23_legacy_conflict").filename).toMatch(/\.jpg$/);
    expect(text("FS21_pdf_openaction_js")).toMatch(/\/OpenAction[\s\S]*\/JavaScript/);
    expect(text("FS27_literal_html_text")).toContain("<");
    expect(sample("FS27_literal_html_text").filename).toMatch(/\.txt$/);
  });
});

describe("the widget's glue", () => {
  it("decodes hex", () => {
    expect(Array.from(hexToBytes("89504e47"))).toEqual([0x89, 0x50, 0x4e, 0x47]);
    expect(hexToBytes("")).toHaveLength(0);
  });

  it("reads at most SIGNATURE_BYTES, as classifyBlob does", async () => {
    const big = new Blob([new Uint8Array(SIGNATURE_BYTES + 10).fill(65)]);
    const head = await readHead(big);
    expect(head).toHaveLength(SIGNATURE_BYTES);
    expect(classifyFile("x.txt", "text/plain", head)).toEqual(await classifyBlob("x.txt", "text/plain", big));
    const png = sample("FS01_png");
    const blob = new Blob([hexToBytes(png.head_hex)]);
    expect(Array.from(await readHead(blob))).toEqual(Array.from(hexToBytes(png.head_hex)));
  });

  it("dumps bytes as offset, hex and ASCII", () => {
    const png = hexToBytes(sample("FS01_png").head_hex);
    expect(hexDump(png, 16).split("\n")).toEqual(["0000  89 50 4e 47 0d 0a 1a 0a  .PNG....", "0008  00 00 00 0d 49 48 44 52  ....IHDR"]);
    expect(hexDump(hexToBytes("414243"), 64)).toBe("0000  41 42 43                 ABC");
    expect(hexDump(new Uint8Array(), 64)).toBe("");
  });

  it("counts a HEIC photo as identified, though it has no preview", () => {
    const g = goldens.find((x) => x.id === "FS30_heic")!;
    const heic = classifyFile(g.filename, g.declared_type, hexToBytes(g.head_hex));
    expect(heic.previewKind).toBe("unsupported");
    expect(known(heic)).toBe(true);
    expect(known(BINARY_SAFETY)).toBe(false);
  });

  it("passes a blank declared type as none", () => {
    expect(declaredType("")).toBeNull();
    expect(declaredType("image/png")).toBe("image/png");
    expect(byteCount(1)).toBe("1 byte");
    expect(byteCount(SIGNATURE_BYTES)).toBe("65,536 bytes");
  });

  it("explains a refusal with the real fileMetadata", () => {
    // The widget's three checks: the name alone, then the name with the declared type, then the bytes.
    expect(fileMetadata("scan.png", null).previewKind).toBe("image");
    expect(fileMetadata("scan.jpg", "application/pdf")).toBe(BINARY_SAFETY);
    expect(fileMetadata("scan.svg", null)).toBe(BINARY_SAFETY);
    expect(classify("FS15_svg_named_png")).toBe(BINARY_SAFETY);
  });
});

describe("what the page's prose states", () => {
  const prose = section("File type check");

  it("names the functions and the byte limit", () => {
    for (const name of ["classifyFile", "classifyBlob", "classify_file", "safeFileName", "SIGNATURE_BYTES"]) expect(prose, name).toContain(`\`${name}\``);
    expect(prose).toContain(SIGNATURE_BYTES.toLocaleString("en-GB"));
  });

  it("describes unknown binary as the code defines it", () => {
    expect(prose).toContain(`\`${BINARY_SAFETY.contentType}\``);
    expect(prose).toContain(`\`.${BINARY_SAFETY.suffix}\``);
    expect(BINARY_SAFETY.disposition).toBe("attachment");
  });

  it("says the disguised HTML and SVG are unknown binary, because they are", () => {
    expect(classify("FS13_html_as_pdf")).toBe(BINARY_SAFETY);
    expect(classify("FS15_svg_named_png")).toBe(BINARY_SAFETY);
  });

  it("says a PDF with a script is still a PDF, because it is", () => {
    const result = classify("FS21_pdf_openaction_js");
    expect(result.contentType).toBe("application/pdf");
    expect(prose).toContain(`\`${result.contentType}\``);
  });

  it("shows the widget", () => {
    expect(prose).toContain("<FileSafetyLab />");
  });
});

describe("file-safety sources", () => {
  it("links only to files that exist", () => {
    for (const p of Object.values(FILE_SAFETY).flat()) expect(existsSync(path.join(REPO_ROOT, p)), p).toBe(true);
  });
});
