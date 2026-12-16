import vectors from "../../../tests/fixtures/password_policy_errors.json";
import { PASSWORD_HINT, PASSWORD_LENGTH_MESSAGE, PASSWORD_PREDICTABLE_MESSAGE, passwordPolicyError } from "./authMessages";
import { describe, expect, it } from "vitest";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import * as messages from "./authMessages";
import { formatDateTime, setUserFormatPreferences, clearUserFormatPreferences } from "./utils";

it("keeps field and copy identical to the shared vectors", () => {
  expect(PASSWORD_HINT).toBe(vectors.hint);
  expect(PASSWORD_LENGTH_MESSAGE).toBe("Use 12 to 256 characters.");
  expect(PASSWORD_PREDICTABLE_MESSAGE).toBe(vectors.cases[0].expected!.message);
  for (const vector of vectors.cases) {
    expect(passwordPolicyError(vector.status, vector.detail)).toEqual(vector.expected);
    if (vector.expected) {
      expect(passwordPolicyError(vector.status, { ...vector.detail, message: "Untrusted server copy" })).toEqual(vector.expected);
    }
  }
  expect(passwordPolicyError(422, undefined)).toBeNull();
});

const fixture = JSON.parse(readFileSync(resolve(process.cwd(), "../tests/fixtures/auth_messages_v1.json"), "utf8")) as {
  signinCodeCases: { input: string; code: string | null }[];
  now: number;
  constants: Record<string, string>;
  cases: { header: string | null; date: string | null; seconds: number; copy: string }[];
  remainingCases: { remaining: number; seconds: number }[];
  dateCases: { epoch: number; zone: string; formatted: string }[];
  reauthFactorCases: { status: number; detail: unknown; copy: string | null }[];
  deviceClockCases: { now: number; issued_at: number; expires_at: number; outside: boolean }[];
  resetHoldNoticeCases: { kind: string | null; banner: string | null; title: string; body: string }[];
};

describe("shared auth message fixture bytes", () => {
  it.each(fixture.reauthFactorCases)("maps reauth factor detail $detail at $status", (row) => {
    expect(messages.reauthFactorMessage({ status: row.status, detail: row.detail, message: "Unrelated fallback" }))
      .toBe(row.copy ?? undefined);
  });

  it.each(fixture.resetHoldNoticeCases)("words the reset-hold bell row for kind $kind", (row) => {
    expect(messages.resetHoldNotice(row.kind, row.banner)).toEqual({ title: row.title, body: row.body });
  });

  it.each(fixture.deviceClockCases)("judges the device clock at $now against $issued_at–$expires_at", (row) => {
    expect(messages.epochOutsideDeviceClock(row.now, row.issued_at, row.expires_at)).toBe(row.outside);
  });

  it.each(fixture.cases)("parses $header against $date", (row) => {
    const retry = messages.parseAuthRetry(row.header, row.date, fixture.now);
    expect(retry.retryAfterSeconds).toBe(row.seconds);
    expect(retry.deadlineEpochSeconds).toBe(fixture.now + row.seconds);
    expect(retry.afterDate).toBe(row.seconds > 86400);
    expect(messages.authWaitMessage(retry, "FORMATTED_DEADLINE")).toBe(row.copy);
  });

  it.each(Object.entries(fixture.constants))("keeps exact %s copy", (key, copy) => {
    expect(messages[key as keyof typeof messages]).toBe(copy);
  });

  it.each(fixture.remainingCases)("rounds $remaining remaining seconds upward", (row) => {
    const retry = messages.remainingAuthRetry(messages.parseAuthRetry("120", null, fixture.now),
      fixture.now + 120 - row.remaining);
    expect(retry.retryAfterSeconds).toBe(row.seconds);
    expect(retry.deadlineEpochSeconds).toBe(fixture.now + 120);
  });

  it("does not shorten a long deadline or interpret overflow as a date", () => {
    expect(messages.parseAuthRetry("172800", null, fixture.now).deadlineEpochSeconds).toBe(fixture.now + 172800);
    expect(messages.parseAuthRetry("999999999999999999999999", null, fixture.now).retryAfterSeconds).toBe(60);
  });

  it.each(fixture.dateCases)("formats the account deadline in $zone", (row) => {
    setUserFormatPreferences({ date_style: "dmy", time_style: "h24", timezone: row.zone });
    expect(formatDateTime(row.epoch * 1000)).toBe(row.formatted);
    clearUserFormatPreferences();
  });
});

it.each(fixture.signinCodeCases)("normalizes only a whole canonical sign-in code: $input", row => {
  expect(messages.normalizeSigninCode(row.input)).toBe(row.code);
});
