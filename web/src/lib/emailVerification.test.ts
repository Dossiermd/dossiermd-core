import { describe, expect, it } from "vitest";
import { ApiError } from "./api";
import {
  CODE_INVALID_COPY,
  CODE_LENGTH,
  canVerify,
  changeCodeSentCopy,
  codeErrorMessage,
  codeSentCopy,
  emailBadge,
  isCompleteCode,
  isVerificationSent,
  normalizeCode,
  PENDING_COPY,
  CANCEL_CHANGE_COPY,
  CANCEL_CHANGE_FAILED_COPY,
  CHANGE_CANCELLED_COPY,
  RESEND_COPY,
  UNVERIFIED_COPY,
  VERIFIED_COPY,
} from "./emailVerification";

// TWIN vectors — identical in android TwinLogicTest.kt and ios TwinLogicTests.swift.
describe("emailVerification twin", () => {
  it("normalises pasted codes", () => {
    expect(normalizeCode(" 012 345 ")).toBe("012345");
    expect(normalizeCode("012-345")).toBe("012345");
    expect(normalizeCode("\t012345\n")).toBe("012345");
    expect(normalizeCode("012\u0085345")).toBe("012345");
    expect(normalizeCode("\ufeff012345")).toBe("012345");
    expect(normalizeCode("012\u00a0345")).toBe("012345");
    expect(normalizeCode("０１２３４５")).toBe("");
  });
  it("accepts exactly six ASCII digits", () => {
    expect(CODE_LENGTH).toBe(6);
    expect(isCompleteCode("012345")).toBe(true);
    expect(isCompleteCode("012 345")).toBe(true);
    expect(isCompleteCode("012\u0085345")).toBe(true);
    expect(isCompleteCode("01234")).toBe(false);
    expect(isCompleteCode("0123456")).toBe(false);
    expect(isCompleteCode("01234a")).toBe(false);
    expect(isCompleteCode("０１２３４５")).toBe(false); // full-width digits are not ASCII
  });
  it("maps status to badge and action", () => {
    expect(emailBadge("verified")).toBe("Verified");
    expect(emailBadge("unverified")).toBe("Unverified");
    expect(emailBadge("unchecked")).toBeNull();
    expect(canVerify("unverified")).toBe(true);
    expect(canVerify("verified")).toBe(false);
    expect(canVerify("unchecked")).toBe(false);
  });
  it("pins the shared copy", () => {
    expect(CODE_INVALID_COPY).toBe("That code is wrong or has expired.");
    expect(codeSentCopy("a@b.c")).toBe("We sent a 6-digit code to a@b.c.");
    expect(changeCodeSentCopy("a@b.c")).toBe("If this address can be used, we sent a 6-digit code to a@b.c.");
    expect(RESEND_COPY).toBe("Didn't get it? Resend");
    expect(VERIFIED_COPY).toBe("Verified");
    expect(UNVERIFIED_COPY).toBe("Unverified");
    expect(PENDING_COPY).toBe("Waiting for confirmation");
    expect(CANCEL_CHANGE_COPY).toBe("Cancel change");
    expect(CHANGE_CANCELLED_COPY).toBe("Email change cancelled.");
    expect(CANCEL_CHANGE_FAILED_COPY).toBe("Couldn't cancel the change. Try again.");
  });
  it("recognises the verification-sent body", () => {
    expect(isVerificationSent({ status: "verification_sent" })).toBe(true);
    expect(isVerificationSent({ access_token: "x" })).toBe(false);
    expect(isVerificationSent(undefined)).toBe(false);
  });
});

describe("codeErrorMessage", () => {
  it("uses invalid-code copy for code_invalid even with a server message", () => {
    expect(codeErrorMessage(new ApiError(400, "x", { code: "code_invalid", message: "server detail" })))
      .toBe("That code is wrong or has expired.");
  });

  it.each([
    ["signup_unavailable", "This sign-up can no longer be completed. Sign in, or reset your password."],
    ["email_unavailable", "That address can no longer be used. Try a different one."],
    ["other_failure", "This request can no longer be completed."],
  ])("preserves the message for %s", (code, message) => {
    expect(codeErrorMessage(new ApiError(400, "x", { code, message }))).toBe(message);
  });

  it.each([undefined, "legacy detail", { message: "legacy message" }])(
    "uses invalid-code copy for a 400 without a structured code (%s)",
    (detail) => {
      expect(codeErrorMessage(new ApiError(400, "x", detail))).toBe("That code is wrong or has expired.");
    },
  );

  it.each([
    new ApiError(400, "x", { code: "signup_unavailable" }),
    new ApiError(400, "x", { code: "signup_unavailable", message: 123 }),
    new ApiError(500, "x", { code: "signup_unavailable", message: "server detail" }),
    new Error("offline"),
  ])("leaves other errors to the caller's generic copy (%s)", (error) => {
    expect(codeErrorMessage(error)).toBeNull();
  });
});
