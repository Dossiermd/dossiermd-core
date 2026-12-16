import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";
import { SECURITY_ACTIVITY_FALLBACK, SECURITY_ACTIVITY_LABELS, securityActivityLabel } from "./securityActivity";

const fixture = JSON.parse(readFileSync(resolve(process.cwd(), "../tests/fixtures/security_activity_v1.json"), "utf8")) as {
  fallback: string;
  labels: Record<string, string>;
};

describe("security activity labels", () => {
  it("matches the shared fixture byte for byte", () => {
    expect(SECURITY_ACTIVITY_FALLBACK).toBe(fixture.fallback);
    expect(SECURITY_ACTIVITY_LABELS).toEqual(fixture.labels);
  });
  it.each(Object.entries(fixture.labels))("%s reads %s", (action, label) => {
    expect(securityActivityLabel(action)).toBe(label);
  });
  it.each(["new_action_from_a_newer_server", "", "constructor", "toString"])("an unknown action %j reads the fallback", (action) => {
    expect(securityActivityLabel(action)).toBe(fixture.fallback);
  });
});
