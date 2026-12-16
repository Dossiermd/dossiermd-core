// Twins: Android QuotaMessagesTest.kt ↔ iOS QuotaMessagesTests.swift, on tests/fixtures/quota_messages_v1.json.
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";
import { parseAuthRetry } from "@dossiermd/shared/authRetry";
import { ApiError } from "./api";
import { dropsCreateKey } from "./idempotency";
import { isDefiniteRefusal } from "./useFormWrite";
import {
  FAMILY_ALREADY_EXISTS_MESSAGE, MEMBER_LIMIT_MESSAGE, PERSON_CREATION_LIMIT_MESSAGE, STORAGE_LIMIT_MESSAGE,
  USER_LIMIT_MESSAGE, quotaMessage, quotaRefusalOf, quotaRefusalText,
} from "./quotaMessages";

const fixture = JSON.parse(readFileSync(resolve(process.cwd(), "../tests/fixtures/quota_messages_v1.json"), "utf8")) as {
  refusals: { status: number; code: string; message: string }[];
  not_quota: { status: number; code: string | null }[];
  waits: { retry_after_seconds: number; text: string }[];
};

describe("quotaMessage", () => {
  it("pins every exact message verbatim", () => {
    expect(fixture.refusals.map((r) => r.message)).toEqual([
      MEMBER_LIMIT_MESSAGE, USER_LIMIT_MESSAGE, STORAGE_LIMIT_MESSAGE, FAMILY_ALREADY_EXISTS_MESSAGE,
      PERSON_CREATION_LIMIT_MESSAGE,
    ]);
    for (const r of fixture.refusals) expect(quotaMessage(r.status, r.code)).toBe(r.message);
  });

  it("is absent for a wrong status, an unknown code, a role 403 or no code", () => {
    for (const r of fixture.not_quota) expect(quotaMessage(r.status, r.code)).toBeUndefined();
    expect(quotaMessage(409, undefined)).toBeUndefined();
    expect(quotaMessage(409, "constructor")).toBeUndefined();
  });

  it("appends the server's own wait to the daily person limit only", () => {
    const now = 1_767_225_600;
    for (const w of fixture.waits) {
      const wait = parseAuthRetry(String(w.retry_after_seconds), null, now);
      expect(quotaRefusalText(429, "person_creation_limit", wait, "unused")).toBe(w.text);
    }
    const wait = parseAuthRetry("3600", null, now);
    expect(quotaRefusalText(409, "member_limit_reached", wait, "x")).toBe(MEMBER_LIMIT_MESSAGE);
    expect(quotaRefusalText(429, "person_creation_limit", undefined, "x")).toBe(PERSON_CREATION_LIMIT_MESSAGE);
    expect(quotaRefusalText(429, "rate_limited", wait, "x")).toBeUndefined();
  });
});

describe("quota refusals in the keyed-form rules", () => {
  const quota = (status: number, code: string) =>
    new ApiError(status, quotaMessage(status, code)!, { code, message: quotaMessage(status, code) }, true);

  it("a quota 409 is a definite refusal, never a spent key", () => {
    for (const r of fixture.refusals) {
      const error = quota(r.status, r.code);
      expect(quotaRefusalOf(error)).toBe(r.message);
      expect(dropsCreateKey(error)).toBe(false);
      expect(isDefiniteRefusal(error)).toBe(true);
    }
  });

  it("other 409s still spend the key; an HTML answer is not a quota refusal", () => {
    expect(dropsCreateKey(new ApiError(409, "idempotency key already used", undefined, true))).toBe(true);
    expect(dropsCreateKey(new ApiError(409, "x", { code: "private_source", message: "x" }, true))).toBe(true);
    expect(quotaRefusalOf(new ApiError(409, "Conflict", undefined, false))).toBeUndefined();
    expect(quotaRefusalOf(new ApiError(403, "x", { code: "member_limit_reached" }, true))).toBeUndefined();
  });
});
