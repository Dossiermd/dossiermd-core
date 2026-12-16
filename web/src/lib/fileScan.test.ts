import { describe, expect, it } from "vitest";
import {
  FILE_BLOCKED_NOTIFICATION, SCAN_BLOCKED_ERROR, SCAN_BLOCKED_LABEL, SCAN_PENDING_ERROR,
  SCAN_PENDING_HINT, SCAN_PENDING_LABEL, SHARE_WAIT_ERROR, FILE_BLOCKED_TITLE, SCAN_BLOCKED_HINT,
  isFileServable, scanErrorMessage, scanRefetchInterval, scanPollDelayMs, scanStatusLabel,
} from "./fileScan";

describe("fileScan twin", () => {
  it("copy is frozen", () => {
    expect(SCAN_PENDING_LABEL).toBe("Checking file…");
    expect(SCAN_PENDING_HINT).toBe(
      "Every file is checked for viruses before it can be opened or shared. This usually takes a few seconds, or a minute or two if the checker was idle.",
    );
    expect(SCAN_BLOCKED_LABEL).toBe("Removed");
    expect(SCAN_BLOCKED_HINT).toBe(
      "This file didn't pass the security check, so it was removed. It was never shared.",
    );
    expect(SCAN_PENDING_ERROR).toBe("This file is still being checked. It'll be ready in a minute or two.");
    expect(SCAN_BLOCKED_ERROR).toBe("This file was removed because it didn't pass the security check.");
    expect(FILE_BLOCKED_NOTIFICATION).toBe(
      "A file didn't pass the security check and was removed. It was never shared.",
    );
    expect(FILE_BLOCKED_TITLE).toBe("File removed");
    expect(SHARE_WAIT_ERROR).toBe("You can share this file once it's been checked.");
  });
  it("labels", () => {
    expect(scanStatusLabel("pending")).toBe("Checking file…");
    expect(scanStatusLabel("blocked")).toBe("Removed");
    expect(scanStatusLabel("clean")).toBeNull();
    expect(scanStatusLabel("not_scanned")).toBeNull();
    expect(scanStatusLabel(null)).toBeNull();
  });
  it("servable", () => {
    expect(isFileServable("clean")).toBe(true);
    expect(isFileServable("not_scanned")).toBe(true);
    expect(isFileServable("pending")).toBe(false);
    expect(isFileServable("blocked")).toBe(false);
    // Missing approval is unavailable, including legacy rows.
    expect(isFileServable(null)).toBe(false);
    expect(isFileServable(undefined)).toBe(false);
    expect(isFileServable("some_future_state")).toBe(false);
  });
  it("errors", () => {
    expect(scanErrorMessage(409, "file_scan_pending")).toBe(SCAN_PENDING_ERROR);
    expect(scanErrorMessage(410, "file_blocked")).toBe(SCAN_BLOCKED_ERROR);
    expect(scanErrorMessage(409, "something_else")).toBeNull();
    expect(scanErrorMessage(404, "file_blocked")).toBeNull();
  });
  it("poll cadence", () => {
    expect(scanPollDelayMs(0)).toBe(5000);
    expect(scanPollDelayMs(119_999)).toBe(5000);
    expect(scanPollDelayMs(120_000)).toBe(30000);
    expect(scanPollDelayMs(599_999)).toBe(30000);
    expect(scanPollDelayMs(600_000)).toBeNull();
  });

  it("scanRefetchInterval polls only while a row is pending, from first sight", () => {
    const seen: { at: number | null } = { at: null };
    expect(scanRefetchInterval([{ scan_status: "clean" }], seen, 0)).toBe(false);
    expect(scanRefetchInterval([{ scan_status: "pending" }], seen, 1_000)).toBe(5000);
    expect(scanRefetchInterval([{ scan_status: "pending" }], seen, 1_000 + 130_000)).toBe(30000);
    expect(scanRefetchInterval([{ scan_status: "pending" }], seen, 1_000 + 700_000)).toBe(false);
    // Nothing pending any more: the clock resets, so a later upload polls again at 5 s.
    expect(scanRefetchInterval(undefined, seen, 2_000_000)).toBe(false);
    expect(scanRefetchInterval([{ scan_status: "pending" }], seen, 3_000_000)).toBe(5000);
  });
});

it("aggregates collection verdicts without treating missing as approval", async () => {
  const { collectionScanStatus } = await import("./fileScan");
  expect(collectionScanStatus([{scan_status: "clean"}, {scan_status: "pending"}])).toBe("pending");
  expect(collectionScanStatus([{scan_status: "clean"}, {scan_status: null}])).toBe("clean");
  expect(collectionScanStatus([{scan_status: "blocked"}])).toBe("blocked");
  expect(collectionScanStatus([{scan_status: "blocked"}, {scan_status: null}])).toBeNull();
  expect(collectionScanStatus([])).toBeNull();
  // Missing originals (same vectors in FileScanGateTest.kt / FileScanGateTests.swift): a missing original
  // counts as blocked — left out, never pending, never approving the study.
  expect(collectionScanStatus([{scan_status: "clean", file_available: false}])).toBe("blocked");
  expect(collectionScanStatus([{scan_status: "pending", file_available: false}])).toBe("blocked");
  expect(collectionScanStatus([{scan_status: "pending", file_available: false}, {scan_status: "clean"}])).toBe("clean");
  expect(collectionScanStatus([{scan_status: "clean", file_available: false}, {scan_status: "pending"}])).toBe("pending");
});

// TWIN: TwinLogicTest.kt FileScanTwinTest ↔ TwinLogicTests.swift: a metadata-only archive
// import has no original — final, never "checking", never "removed by the security check".
describe("missing original (file_available false)", () => {
  it("has its own frozen copy, label and 410 message", async () => {
    const scan = await import("./fileScan");
    expect(scan.FILE_UNAVAILABLE_LABEL).toBe("Original not included");
    expect(scan.FILE_UNAVAILABLE_ERROR).toBe("Original file was not included in the archive.");
    for (const status of ["pending", "blocked", "clean", "not_scanned", null]) {
      expect(scan.scanStatusLabel(status, false)).toBe("Original not included");
      expect(scan.isFileServable(status, false)).toBe(false);
    }
    expect(scan.scanStatusLabel("blocked", true)).toBe("Removed");
    expect(scan.isFileServable("clean", true)).toBe(true);
    expect(scan.scanErrorMessage(410, "file_unavailable")).toBe(
      "Original file was not included in the archive.",
    );
    expect(scan.scanErrorMessage(409, "file_unavailable")).toBeNull();
    const seen = { at: null as number | null };
    expect(scan.scanRefetchInterval([{ scan_status: "pending", file_available: false }], seen, 0)).toBe(false);
    expect(scan.scanRefetchInterval([{ scan_status: "pending" }], seen, 0)).toBe(5_000);
  });
});
