import { describe, expect, it, vi } from "vitest";
import { DOCUMENT_TYPES, EMAIL_PREVIEW_MAX_CHARS, cappedPreviewText, PREVIEW_SHORTENED_NOTE, cdaToHtml, decodeCdaText, documentName, hasXmlDeclarations, documentReviewPath, documentTypeIcon, documentTypeLabel, formatBytes, isScanCollection, oversizeMessage, parseEmail, viewerKind } from "./documents";
import { AtSign } from "lucide-react";

describe("documentName", () => {
  it("uses the custom label verbatim and falls back to the original filename", () => {
    const filename = "987hsdf98.pdf";
    expect(documentName({ filename, display_name: "Sleep_test-results.final" })).toBe("Sleep_test-results.final");
    expect(documentName({ filename, display_name: null })).toBe(filename);
    expect(documentName({ filename })).toBe(filename);
  });
});

describe("documentReviewPath", () => {
  it("targets the extraction route and carries both the document and its owner", () => {
    expect(documentReviewPath("doc 1", "person/2")).toBe(
      "/documents/extract?doc=doc+1&member=person%2F2",
    );
  });
});

describe("viewerKind (which in-app preview a document gets)", () => {
  it("previews .ket (Kettering report) as text — even when stored as a generic MIME", () => {
    // Regression: a .ket stored as octet-stream used to fall through to "unsupported"
    // (no preview). It's text by extension regardless of the stored content-type.
    expect(viewerKind("text/plain", "report.ket")).toBe("text");
    expect(viewerKind("application/octet-stream", "2026-02-05 15-45-24-609.ket")).toBe("text");
    expect(viewerKind("", "x.ket")).toBe("text");
  });

  it("requires compatible MIME and suffix before byte validation", () => {
    expect(viewerKind("application/pdf", "x.bin")).toBe("unsupported");
    expect(viewerKind("application/octet-stream", "scan.pdf")).toBe("pdf");
    expect(viewerKind("image/png", "x")).toBe("unsupported");
    expect(viewerKind("application/octet-stream", "photo.jpg")).toBe("image");
    expect(viewerKind("message/rfc822", "x")).toBe("unsupported");
    expect(viewerKind("application/octet-stream", "note.eml")).toBe("email");
    expect(viewerKind("text/csv", "data.csv")).toBe("text");
    expect(viewerKind("application/octet-stream", "mystery.bin")).toBe("unsupported");
  });
});

describe("isScanCollection (which collections get the DICOM viewers)", () => {
  const eml = { content_type: "message/rfc822", filename: "message.eml" };
  const pdf = { content_type: "application/pdf", filename: "letter.pdf" };
  const dcm = { content_type: "application/octet-stream", filename: "IM0001.dcm" };

  it("treats an Imaging collection as a scan, even before its files are known", () => {
    expect(isScanCollection("imaging")).toBe(true);
    expect(isScanCollection("imaging", [pdf])).toBe(true);
  });

  it("never treats a filed email as a scan", () => {
    expect(isScanCollection("email")).toBe(false);
    expect(isScanCollection("email", [eml, pdf])).toBe(false);
  });

  it("treats any other collection as a scan only when it holds a DICOM file", () => {
    expect(isScanCollection("other", [pdf])).toBe(false);
    expect(isScanCollection("other", [pdf, dcm])).toBe(true);
    expect(isScanCollection("other", [{ content_type: "application/dicom", filename: "IM0002" }])).toBe(false);
  });
});

describe("oversizeMessage (N31 upload-cap pre-check)", () => {
  const MB = 1024 * 1024;
  const fileOf = (name: string, bytes: number) => new File([new Uint8Array(bytes)], name);

  it("oversizeMessageNamesTheFileAndTheCap", () => {
    const small = fileOf("note.pdf", 10);
    const big = fileOf("mri.pdf", 2 * MB);
    const bigger = fileOf("ct.pdf", 3 * MB);
    // An unknown cap leaves the server to decide.
    expect(oversizeMessage([big], null)).toBe(null);
    expect(oversizeMessage([small], MB)).toBe(null);
    expect(oversizeMessage([small, big], MB)).toBe(
      `mri.pdf is ${formatBytes(2 * MB)}. Files can be up to ${formatBytes(MB)}.`,
    );
    // Several over the cap: the FIRST is named.
    expect(oversizeMessage([small, big, bigger], MB)).toMatch(/^mri\.pdf is /);
  });
});

describe("the email document type (email in)", () => {
  it("labels, orders and draws the email type", () => {
    expect(documentTypeLabel("email")).toBe("Email");
    expect(DOCUMENT_TYPES.map((t) => t.value).slice(-2)).toEqual(["email", "other"]);
    expect(documentTypeIcon("email")).toBe(AtSign);
  });
});

describe("CDA entity handling (Android/iOS twins)", () => {
  it("does not include an external entity in the narrative", () => {
    const xml = `<!DOCTYPE ClinicalDocument [<!ENTITY secret SYSTEM "file:///etc/passwd">]>
      <ClinicalDocument><title>&secret;</title></ClinicalDocument>`;
    expect(cdaToHtml(xml)).not.toContain("root:");
  });

  // Same vectors as Android CdaViewerTest.kt and iOS CdaViewerTests.swift.
  it.each([
    `<!DOCTYPE ClinicalDocument [<!ENTITY s "x">]>\n<ClinicalDocument><title>&s;</title></ClinicalDocument>`,
    `<?xml version="1.0"?>\n<!doctype ClinicalDocument>\n<ClinicalDocument><title>Lower case</title></ClinicalDocument>`,
    `<ClinicalDocument><title>Stray</title><!ENTITY s "y"></ClinicalDocument>`,
  ])("refuses any DOCTYPE or ENTITY declaration before parsing: %s", (xml) => {
    const parse = vi.spyOn(DOMParser.prototype, "parseFromString");
    expect(hasXmlDeclarations(xml)).toBe(true);
    expect(cdaToHtml(xml)).toBe("");
    expect(parse).not.toHaveBeenCalled();
    parse.mockRestore();
  });

  it("still renders a plain CDA", () => {
    const xml = `<?xml version="1.0" encoding="UTF-8"?>\n<ClinicalDocument xmlns="urn:hl7-org:v3"><title>Discharge summary</title>
      <component><structuredBody><component><section><title>Medications</title>
      <text>Aspirin 75 mg</text></section></component></structuredBody></component></ClinicalDocument>`;
    expect(hasXmlDeclarations(xml)).toBe(false);
    expect(cdaToHtml(xml)).toBe("<h2>Discharge summary</h2>\n<section><h3>Medications</h3><p>Aspirin 75 mg</p></section>");
  });

  // CDA text is encoded once by the shared escapeMarkupText twin, so markup-
  // looking titles and entity-looking text come back as literal text with no new elements.
  it("renders hostile CDA text as literal text through the shared encoder", () => {
    const title = `<img src=x onerror="alert(1)"> it's "q"`;
    const body = "</p><script>bad()</script> &lt;literal&gt; & more";
    const xmlText = (s: string) => s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
    const xml = `<ClinicalDocument xmlns="urn:hl7-org:v3"><title>${xmlText(title)}</title>
      <component><structuredBody><component><section><title>T</title>
      <text>${xmlText(body)}</text></section></component></structuredBody></component></ClinicalDocument>`;
    const html = cdaToHtml(xml);
    expect(html).toContain("&lt;img src=x onerror=&quot;alert(1)&quot;&gt; it&#x27;s &quot;q&quot;");
    const rendered = new DOMParser().parseFromString(`<div>${html}</div>`, "text/html");
    expect(rendered.querySelectorAll("img, script")).toHaveLength(0);
    expect(rendered.querySelector("h2")?.textContent).toBe(title);
    expect(rendered.querySelector("p")?.textContent).toBe(body);
  });

  // Same vectors as Android CdaViewerTest.kt and iOS CdaViewerTests.swift. A BOM-less UTF-16/
  // UTF-32 file reads as UTF-8 with a NUL beside every ASCII byte, so its DOCTYPE never matches
  // the scan, while a parser that sniffs the bytes (iOS libxml2) would read it in full.
  const entityDoc = (encoding: string) =>
    `<?xml version="1.0" encoding="${encoding}"?><!DOCTYPE ClinicalDocument [<!ENTITY s "XXE-SENTINEL">]><ClinicalDocument><title>&s;</title></ClinicalDocument>`;
  const utf16le = (s: string) => Uint8Array.from([...s].flatMap((c) => [c.charCodeAt(0) & 0xff, c.charCodeAt(0) >> 8]));
  const utf32be = (s: string) => Uint8Array.from([...s].flatMap((c) => [0, 0, c.charCodeAt(0) >> 8, c.charCodeAt(0) & 0xff]));
  const latin1 = (s: string) => Uint8Array.from([...s].map((c) => c.charCodeAt(0)));
  const dose = (encoding: string) =>
    `<?xml version="1.0" encoding="${encoding}"?><ClinicalDocument><title>Dose</title><component><structuredBody><component><section><title>Medications</title><text>5 µg</text></section></component></structuredBody></component></ClinicalDocument>`;

  it.each([
    ["UTF-16LE", utf16le(entityDoc("UTF-16"))],
    ["UTF-32BE", utf32be(entityDoc("UTF-32"))],
  ])("refuses a BOM-less %s file, whose declarations hide between NULs", (_, bytes) => {
    expect(hasXmlDeclarations(new TextDecoder().decode(bytes))).toBe(false);
    expect(decodeCdaText(bytes)).toBeNull();
  });

  it("refuses a non-UTF-8 CDA instead of rendering replacement characters", () => {
    expect(decodeCdaText(latin1(dose("ISO-8859-1")))).toBeNull();
    const utf8 = decodeCdaText(new TextEncoder().encode(dose("UTF-8")));
    expect(cdaToHtml(utf8 ?? "")).toBe("<h2>Dose</h2>\n<section><h3>Medications</h3><p>5 µg</p></section>");
  });

  it("drops one leading BOM, and a declared encoding cannot re-read the scanned text", () => {
    expect(decodeCdaText(new Uint8Array([0xef, 0xbb, 0xbf, 0x3c, 0x61, 0x2f, 0x3e]))).toBe("<a/>");
    // Only one: a second BOM stays in the text.
    expect(decodeCdaText(new Uint8Array([0xef, 0xbb, 0xbf, 0xef, 0xbb, 0xbf, 0x3c, 0x61, 0x2f, 0x3e]))).toBe("﻿<a/>");
    const declared = decodeCdaText(new TextEncoder().encode(
      `<?xml version="1.0" encoding="UTF-16"?><ClinicalDocument><title>Declared UTF-16</title></ClinicalDocument>`));
    expect(cdaToHtml(declared ?? "")).toBe("<h2>Declared UTF-16</h2>");
  });
});

/**
 * parseEmail — TWIN with Android `ui/EmailPreview.kt` and iOS `UI/EmailPreview.swift`. Vectors
 * E1–E9 are the canonical table (proven against this function), pinned verbatim in
 * `TwinLogicTest.kt` and `TwinLogicTests.swift`.
 */
describe("parseEmail (TWIN)", () => {
  const VECTORS: [string, string, Record<string, string>, string][] = [
    [
      "E1",
      "From: Clinic <clinic@example.com>\nTo: me@example.com\nSubject: Your results\nDate: Tue, 14 Oct 2026 10:40:00 +0100\n\nHello,\nYour results are ready.",
      {
        from: "Clinic <clinic@example.com>",
        to: "me@example.com",
        subject: "Your results",
        date: "Tue, 14 Oct 2026 10:40:00 +0100",
      },
      "Hello,\nYour results are ready.",
    ],
    [
      "E2",
      "From: Clinic <clinic@example.com>\r\nTo: maya@example.com\r\nSubject: Your results\r\nDate: Tue, 14 Oct 2026 09:30:00 +0100\r\n\r\nHello Maya,\r\nYour results are ready.\r\n",
      {
        from: "Clinic <clinic@example.com>",
        to: "maya@example.com",
        subject: "Your results",
        date: "Tue, 14 Oct 2026 09:30:00 +0100",
      },
      "Hello Maya,\r\nYour results are ready.",
    ],
    [
      "E3",
      "Subject: A very\r\n long subject\r\nFrom: a@example.com\r\n\r\nBody line\r\n",
      { subject: "A very long subject", from: "a@example.com" },
      "Body line",
    ],
    [
      "E4",
      'Content-Type: multipart/alternative; boundary="XYZ"\n\n--XYZ\nContent-Type: text/html\n\n<p>Hi <b>there</b></p>\n--XYZ\nContent-Type: text/plain\n\nHi there\n--XYZ--\n',
      { "content-type": 'multipart/alternative; boundary="XYZ"' },
      "Hi there",
    ],
    [
      "E5",
      "Content-Type: text/html\n\n<html><style>p{color:red}</style><p>Dear&nbsp;Maya,</p><p>See you on 14 Oct.</p></html>",
      { "content-type": "text/html" },
      "Dear Maya,  See you on 14 Oct.",
    ],
    [
      "E6",
      "Content-Type: multipart/alternative; boundary=b1\nSubject: Html\n\n--b1\nContent-Type: text/html\n\n<style>p{color:red}</style><p>Hello <b>there</b></p>&nbsp;\n--b1--\n",
      { "content-type": "multipart/alternative; boundary=b1", subject: "Html" },
      "Hello  there",
    ],
    ["E7", "Subject: No body", { subject: "No body" }, ""],
    [
      "E8",
      "Subject: QP\n\nLine one is =\nlong\n\n\n\nEnd",
      { subject: "QP" },
      "Line one is long\n\nEnd",
    ],
    ["E9", "X-Test: 1\nx-test: 2\n\nb", { "x-test": "2" }, "b"],
  ];
  // Shared vectors E10–E13; expected text is pinned again after fixing the web parser.
  VECTORS.push(
    ["E10", "Content-Type: text/html\n\n" + "<style>".repeat(16384) + "Clinical marker", { "content-type": "text/html" }, "Clinical marker"],
    ["E11", "Subject:\u00a0Results\n\nBody", { subject: "Results" }, "Body"],
    ["E12", "Subject: BOM\n\n\ufeffBody\ufeff", { subject: "BOM" }, "Body"],
    ["E13", "Subject:" + "\u00a0".repeat(16384) + "X\u2028Y\n\nBody", {}, "Body"],
  );
  it("bounds repeated unclosed style and tag scans", () => {
    const start = performance.now();
    const raw = "Content-Type: text/html\n\n" + "<style>".repeat(32768) + "Clinical marker";
    expect(parseEmail(raw).body).toBe("Clinical marker");
    expect(parseEmail("Subject: Tags\n\n" + "<a".repeat(32768)).body).toBe("<a".repeat(32768));
    expect(parseEmail("Subject: Tags\n\n<a>" + "<".repeat(32768)).body).toBe("<".repeat(32768));
    expect(performance.now() - start).toBeLessThan(2000);
  });
  it("bounds a malformed header after a long JS whitespace prefix", () => {
    const start = performance.now();
    expect(parseEmail("Subject:" + "\u00a0".repeat(65536) + "X\u2028Y\n\nBody")).toEqual({ headers: {}, body: "Body", truncated: false });
    expect(performance.now() - start).toBeLessThan(2000);
  });
  it("retains JavaScript header-name, whitespace, line-terminator and duplicate rules", () => {
    const cases: [string, Record<string, string>][] = [
      ["Subject:", { subject: "" }],
      ["Subject:\u2028\u2029\r X", { subject: "X" }],
      ["Subject: X\u2028Y", {}],
      ["Subject: X\u2029", {}],
      ["Subject: X\r", { subject: "X" }],
      ["Subject: X\rY", {}],
      ["Subject: X\u0085", { subject: "X\u0085" }],
      ["Subject: X  ", { subject: "X  " }],
      ["Sub_ject: X", {}],
      ["Sub1: X", {}],
      [": X", {}],
      ["-: X", { "-": "X" }],
      ["Subject: First\nsubject: Second", { subject: "Second" }],
    ];
    for (const [raw, headers] of cases) expect(parseEmail(raw + "\n\nBody")).toEqual({ headers, body: "Body", truncated: false });
  });
  it.each(VECTORS)("%s", (_id, raw, headers, body) => {
    expect(parseEmail(raw)).toEqual({ headers, body, truncated: false });
  });
  // Shared with TwinLogicTest.kt ↔ TwinLogicTests.swift: the body is cut at 100,000 UTF-16
  // units (never mid surrogate pair) and the preview says so; exactly the limit is not cut.
  it("caps the preview body and says so", () => {
    expect(EMAIL_PREVIEW_MAX_CHARS).toBe(100_000);
    expect(PREVIEW_SHORTENED_NOTE).toBe("Preview shortened. Download the original to read all of it.");
    const exact = parseEmail("Subject: Long\n\n" + "a".repeat(100_000));
    expect(exact.truncated).toBe(false);
    expect(exact.body.length).toBe(100_000);
    const long = parseEmail("Subject: Long\n\n" + "a".repeat(100_000) + "TAIL");
    expect(long.truncated).toBe(true);
    expect(long.body).toBe("a".repeat(100_000));
    const pair = parseEmail("Subject: Pair\n\n" + "a".repeat(99_999) + "\u{1F600}b");
    expect(pair.truncated).toBe(true);
    expect(pair.body).toBe("a".repeat(99_999));
  });

  // Web half: plain-text and RTF document previews share the cap.
  it("caps a plain-text preview by the same rule", () => {
    expect(cappedPreviewText("a".repeat(100_000))).toEqual({ text: "a".repeat(100_000), truncated: false });
    expect(cappedPreviewText("a".repeat(100_000) + "TAIL")).toEqual({ text: "a".repeat(100_000), truncated: true });
    expect(cappedPreviewText("a".repeat(99_999) + "\u{1F600}b")).toEqual({ text: "a".repeat(99_999), truncated: true });
  });
});
