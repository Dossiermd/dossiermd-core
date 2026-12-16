import { describe, expect, it } from "vitest";
import {
  INTAKE_ALREADY_REVIEWED_MESSAGE,
  INTAKE_ANSWERS_UNPROCESSABLE_MESSAGE,
  INTAKE_CODE_SYSTEM_INVALID_MESSAGE,
  INTAKE_DETAIL_UNAVAILABLE_MESSAGE,
  INTAKE_INVALID_SUBMISSION_MESSAGE,
  INTAKE_LINK_EXHAUSTED_MESSAGE,
  INTAKE_LINK_UNAVAILABLE_MESSAGE,
  INTAKE_MAX_USES_INVALID_MESSAGE,
  INTAKE_PENDING_LIMIT_MESSAGE,
  intakeErrorMessage,
  intakeLinkExhausted,
  loadedCountLabel,
  maxUsesHint,
  usageLine,
} from "./intakeMessages";

// The same vectors pin Android `IntakeAdmissionTest.kt` ↔ iOS `IntakeAdmissionTests.swift`.
describe("intake admission copy", () => {
  it("keeps every sentence byte-identical", () => {
    expect(INTAKE_PENDING_LIMIT_MESSAGE).toBe("This questionnaire cannot be submitted yet. Ask the sender to review pending questionnaires, then try again.");
    expect(INTAKE_ANSWERS_UNPROCESSABLE_MESSAGE).toBe("This saved questionnaire cannot be applied. Review it and add its details manually.");
    expect(INTAKE_MAX_USES_INVALID_MESSAGE).toBe("Choose a use limit from 1 to 100.");
    expect(INTAKE_CODE_SYSTEM_INVALID_MESSAGE).toBe("Choose a listed code system or leave the item uncoded.");
    expect(INTAKE_INVALID_SUBMISSION_MESSAGE).toBe("We couldn't accept these answers. Check the form and try again.");
    expect(INTAKE_ALREADY_REVIEWED_MESSAGE).toBe("This questionnaire has already been reviewed. Refresh the list.");
    expect(INTAKE_LINK_UNAVAILABLE_MESSAGE).toBe("This intake link is unavailable. It may have expired, been revoked or reached its submission limit. Ask the sender for a new link.");
    expect(INTAKE_LINK_EXHAUSTED_MESSAGE).toBe("This link has reached its submission limit. Create a new link to accept more questionnaires.");
    expect(INTAKE_DETAIL_UNAVAILABLE_MESSAGE).toBe("We couldn't load these answers. Try again.");
  });

  it.each([
    [409, { code: "intake_pending_limit", message: "server sentence" }, INTAKE_PENDING_LIMIT_MESSAGE],
    [422, { code: "intake_answers_unprocessable", message: "server sentence" }, INTAKE_ANSWERS_UNPROCESSABLE_MESSAGE],
    [422, [{ type: "greater_than_equal", loc: ["body", "max_uses"], msg: "Input should be >= 1", input: 0, ctx: { ge: 1 } }], INTAKE_MAX_USES_INVALID_MESSAGE],
    [422, [{ type: "enum", loc: ["body", "answers", "conditions", 0, "code_system"], msg: "bad", input: "old-system" }], INTAKE_CODE_SYSTEM_INVALID_MESSAGE],
    [422, [{ loc: ["body", "expires_in_days"] }, { loc: ["body", "max_uses"] }], INTAKE_MAX_USES_INVALID_MESSAGE],
    [400, "invalid submission", INTAKE_INVALID_SUBMISSION_MESSAGE],
    [409, "submission already processed", INTAKE_ALREADY_REVIEWED_MESSAGE],
  ])("maps %i %j", (status, detail, expected) => {
    expect(intakeErrorMessage(status, detail)).toBe(expected);
  });

  it.each([
    [409, { code: "intake_answers_unprocessable" }],
    [422, { code: "intake_pending_limit" }],
    [400, { code: "intake_pending_limit" }],
    [422, [{ loc: ["body", "max_uses", "extra"] }]],
    [422, [{ loc: ["body", "expires_in_days"], input: "max_uses" }]],
    [422, [{ msg: "max_uses" }]],
    [422, "max_uses"],
    [400, "Invalid submission"],
    [422, "invalid submission"],
    [409, "submission already processed!"],
    [409, { code: "medication_review_required", message: "Review" }],
    [404, "submission not found"],
    [500, null],
    [422, null],
    [409, undefined],
  ])("returns null for %i %j", (status, detail) => {
    expect(intakeErrorMessage(status, detail)).toBeNull();
  });

  it("never echoes input, ctx or server text", () => {
    const detail = [{ loc: ["body", "answers", "allergies", 2, "code_system"], msg: "secret-msg", input: "secret-input", ctx: { x: "secret-ctx" } }];
    expect(intakeErrorMessage(422, detail)).not.toMatch(/secret/);
    expect(intakeErrorMessage(409, { code: "intake_pending_limit", message: "secret-message" })).not.toMatch(/secret/);
  });

  it.each([[0, 1, false], [9, 10, false], [10, 10, true], [11, 10, true], [150, 150, true], [149, 150, false]])(
    "intakeLinkExhausted(%i, %i) = %s", (useCount, maxUses, expected) => {
      expect(intakeLinkExhausted(useCount, maxUses)).toBe(expected);
    });

  it("phrases the use limit and usage", () => {
    expect(maxUsesHint(10)).toBe("This link can accept up to 10 submissions.");
    expect(maxUsesHint(1)).toBe("This link can accept up to 1 submission.");
    expect(maxUsesHint(100)).toBe("This link can accept up to 100 submissions.");
    expect(usageLine(3, 10)).toBe("Used 3 of 10");
    expect(usageLine(150, 150)).toBe("Used 150 of 150");
    expect(loadedCountLabel(1)).toBe("Loaded 1 questionnaire");
    expect(loadedCountLabel(100)).toBe("Loaded 100 questionnaires");
  });
});
