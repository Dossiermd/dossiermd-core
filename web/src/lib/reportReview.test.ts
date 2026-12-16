// The pure review reducer. Twin vectors of Android ReportReviewTest ↔ iOS
// ReportReviewTests (same names where they pair).
import { describe, expect, it } from "vitest";
import {
  acknowledgeHereditary,
  applyPreview,
  canContinueReview,
  canFinishReview,
  changeReviewScope,
  continueReview,
  currentReviewToken,
  initialReviewState,
  invalidateReview,
  type ReviewScope,
  startReview,
} from "./reportReview";

const scope: ReviewScope = {
  owner: "1:user", familyId: "f1", memberId: "m1", sections: ["records"], windowDays: null,
  conditionIds: [], hubRef: null, expiresInDays: 14, format: "{}",
};
const preview = (hereditary: unknown[] = []) => ({
  review_token: "fixture-review", review_expires_at: "2026-11-01T12:10:00Z", report: { hereditary },
});

describe("report review state", () => {
  it("emptyHereditaryHasNoAcknowledgment", () => {
    let s = startReview(initialReviewState(), scope);
    s = applyPreview(s, scope, s.generation, preview());
    expect(canContinueReview(s)).toBe(true);
    s = continueReview(s);
    expect(s.phase).toBe("delivery");
    expect(canFinishReview(s, true)).toBe(true);
    expect(currentReviewToken(s)).toBe("fixture-review");
  });

  it("populatedHereditaryRequiresAcknowledgment", () => {
    let s = startReview(initialReviewState(), scope);
    s = applyPreview(s, scope, s.generation, preview([{ relation: "Parent" }]));
    expect(canContinueReview(s)).toBe(false);
    expect(continueReview(s).phase).toBe("review");
    s = acknowledgeHereditary(s, true);
    expect(canContinueReview(s)).toBe(true);
  });

  it("changedScopeClearsReceipt", () => {
    let s = startReview(initialReviewState(), scope);
    s = continueReview(applyPreview(s, scope, s.generation, preview()));
    const unchanged = changeReviewScope(s, { ...scope, conditionIds: [] });
    expect(currentReviewToken(unchanged)).toBe("fixture-review");
    for (const changed of [
      { ...scope, sections: ["records", "documents"] }, { ...scope, expiresInDays: 30 },
      { ...scope, windowDays: 30 }, { ...scope, format: "{\"country\":\"US\"}" }, { ...scope, hubRef: "h1" },
      { ...scope, memberId: "m2" }, { ...scope, familyId: "f2" }, { ...scope, owner: "2:user" },
    ]) {
      const next = changeReviewScope(s, changed);
      expect(currentReviewToken(next)).toBeNull();
      expect(next.phase).toBe("selection");
      expect(next.acknowledgedHereditary).toBe(false);
    }
    expect(currentReviewToken(invalidateReview(s))).toBeNull();
  });

  it("latePreviewCannotCrossOwner", () => {
    const s = startReview(initialReviewState(), scope);
    const moved = changeReviewScope(s, { ...scope, owner: "2:other" });
    expect(applyPreview(moved, scope, s.generation, preview())).toBe(moved);
    const restarted = startReview(s, scope);
    expect(applyPreview(restarted, scope, s.generation, preview()).preview).toBeNull();
  });

  it("partialRendererCannotFinish", () => {
    let s = startReview(initialReviewState(), scope);
    s = continueReview(applyPreview(s, scope, s.generation, preview()));
    expect(canFinishReview(s, false)).toBe(false);
  });
});
