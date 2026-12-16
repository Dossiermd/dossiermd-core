// Twins: Android DocumentReviewTest.kt ↔ iOS DocumentReviewTests.swift, on tests/fixtures/document_review_v1.json.
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";
import {
  MARK_REVIEW_COMPLETE, PANEL_SAVED, PANEL_SAVED_REVIEW_OPEN, PREVIOUSLY_REVIEWED, REFRESH_SUGGESTIONS, REOPEN_REVIEW,
  REVIEW_CHANGED_MESSAGE, REVIEW_HELPER, REVIEW_MARKED_COMPLETE, REVIEW_MARK_FAILED, REVIEW_REOPEN_FAILED,
  REVIEW_UPGRADE_MESSAGE, completeReviewBody, observePreviewVersion, panelSavedMessage, pinReview, reopenReviewBody,
  retireReview, documentReviewRefusal, documentReviewRefusalMessage, documentReviewRefusalOf, reviewStatusLabel,
} from "./documentReview";

interface Fixture {
  copy: Record<string, string>;
  pin: { id: string; parse_status: string | null; version: number | null; expected: number | null }[];
  observe: { id: string; pin_version: number | null; pin_stale: boolean; preview_version: number | null; expected_stale: boolean }[];
  complete_body: { id: string; pin_version: number | null; pin_stale: boolean; expected: unknown }[];
  reopen_body: unknown;
  status_label: { id: string; reviewed_at: string | null; method: string | null; expected: string | null }[];
  refusals: { status: number; code: string; message: string }[];
  not_refusals: { status: number; code: string | null }[];
  panel_saved: { id: string; reviewed_at: string | null; expected: string }[];
}
const fixture = JSON.parse(readFileSync(resolve(process.cwd(), "../tests/fixtures/document_review_v1.json"), "utf8")) as Fixture;

describe("documentReview", () => {
  it("pins every copy constant verbatim", () => {
    expect(fixture.copy).toEqual({
      mark_review_complete: MARK_REVIEW_COMPLETE,
      review_marked_complete: REVIEW_MARKED_COMPLETE,
      previously_reviewed: PREVIOUSLY_REVIEWED,
      reopen_review: REOPEN_REVIEW,
      refresh_suggestions: REFRESH_SUGGESTIONS,
      review_helper: REVIEW_HELPER,
      review_changed_message: REVIEW_CHANGED_MESSAGE,
      review_upgrade_message: REVIEW_UPGRADE_MESSAGE,
      review_mark_failed: REVIEW_MARK_FAILED,
      review_reopen_failed: REVIEW_REOPEN_FAILED,
      panel_saved_review_open: PANEL_SAVED_REVIEW_OPEN,
      panel_saved: PANEL_SAVED,
    });
  });

  it.each(fixture.pin)("pins $id", (c) => {
    expect(pinReview({ parse_status: c.parse_status, extraction_review_version: c.version })).toEqual({ version: c.expected, stale: false });
  });

  it("never pins a non-integer version (web-only: the native DTOs are integers)", () => {
    expect(pinReview({ parse_status: "parsed", extraction_review_version: 7.5 }).version).toBeNull();
  });

  it.each(fixture.observe)("observes $id", (c) => {
    expect(observePreviewVersion({ version: c.pin_version, stale: c.pin_stale }, c.preview_version).stale).toBe(c.expected_stale);
  });

  it("keeps the pinned version when a preview retires it, and a refusal retires it too", () => {
    expect(observePreviewVersion({ version: 7, stale: false }, 8)).toEqual({ version: 7, stale: true });
    expect(retireReview({ version: 7, stale: false })).toEqual({ version: 7, stale: true });
  });

  it.each(fixture.complete_body)("builds the completion body: $id", (c) => {
    expect(completeReviewBody({ version: c.pin_version, stale: c.pin_stale })).toEqual(c.expected);
  });

  it("reopens with no version", () => {
    expect(reopenReviewBody()).toEqual(fixture.reopen_body);
  });

  it.each(fixture.status_label)("labels $id", (c) => {
    expect(reviewStatusLabel({ extraction_reviewed_at: c.reviewed_at, extraction_review_method: c.method })).toBe(c.expected);
  });

  it("maps only the two exact 409 refusals", () => {
    for (const r of fixture.refusals) {
      const refusal = documentReviewRefusal(r.status, r.code);
      expect(refusal).toBe(r.code);
      expect(documentReviewRefusalMessage(refusal!)).toBe(r.message);
      expect(documentReviewRefusalOf({ status: r.status, detail: { code: r.code, message: "server copy" } })).toBe(r.code);
    }
    for (const r of fixture.not_refusals) expect(documentReviewRefusal(r.status, r.code)).toBeNull();
    expect(documentReviewRefusalOf({ status: 409, detail: "document_review_changed" })).toBeNull();
    expect(documentReviewRefusalOf(new Error("offline"))).toBeNull();
    expect(documentReviewRefusalOf(null)).toBeNull();
  });

  it.each(fixture.panel_saved)("panel save copy: $id", (c) => {
    expect(panelSavedMessage({ extraction_reviewed_at: c.reviewed_at })).toBe(c.expected);
  });
});
