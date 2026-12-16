import { expect, it } from "vitest";
import { comparableRecipient, SCHEDULE_PASSWORD_NOTE } from "./sharePasswords";

// ↔ Android ui/SharePasswords.kt ↔ iOS UI/SharePasswords.swift
it("pins the schedule password note byte-for-byte with the native twins", () => {
  expect(SCHEDULE_PASSWORD_NOTE).toBe("Copy this password now — it is shown only once. Each future link from this schedule uses it. Emails do not include it; give it to the recipient another way, such as a text or a call. Already-sent links keep their previous password until they expire or you revoke them.");
});

it.each([
  ["Dr Smith <Smith@Clinic.example.org>", "smith@clinic.example.org"],
  ["recipient@BÜCHER.example", "recipient@xn--bcher-kva.example"],
  ["recipient@bücher.example", "recipient@xn--bcher-kva.example"],
  ["recipient@xn--bcher-kva.example", "recipient@xn--bcher-kva.example"],
  ["recipient@[broken", "recipient@[broken"],
  ["Not an address", "not an address"],
  ["@bücher.example", "@bücher.example"],
])("normalises comparable recipients without throwing (%s)", (input, expected) => {
  expect(comparableRecipient(input)).toBe(expected);
});
