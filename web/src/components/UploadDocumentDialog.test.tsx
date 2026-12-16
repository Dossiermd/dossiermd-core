import { describe, expect, it } from "vitest";
import { keepsLocalCopy } from "./UploadDocumentDialog";

const file = (name: string, type = "application/pdf") => new File(["x"], name, { type });

describe("keepsLocalCopy", () => {
  it("caches a single plain file the server stored under the same name", () => {
    expect(keepsLocalCopy(file("results.pdf"), { filename: "results.pdf" }, false)).toBe(true);
  });

  it("does not cache a zip", () => {
    expect(keepsLocalCopy(file("scans.zip", "application/zip"), { filename: "scans.zip" }, false)).toBe(false);
    expect(keepsLocalCopy(file("SCANS.ZIP", ""), { filename: "SCANS.ZIP" }, false)).toBe(false);
    // A zip content type under another name: the same vector as Android FileScanGateTest and
    // iOS FileScanGateTests (the three keepsLocalCopy halves stay behaviourally identical).
    expect(keepsLocalCopy(file("bundle", "application/zip"), { filename: "bundle" }, false)).toBe(false);
  });

  it("does not cache a password-protected upload", () => {
    expect(keepsLocalCopy(file("results.pdf"), { filename: "results.pdf" }, true)).toBe(false);
  });

  it("does not cache when the stored document is a different file", () => {
    expect(keepsLocalCopy(file("results.pdf"), { filename: "other.pdf" }, false)).toBe(false);
  });
});
