import { expect, it } from "vitest";
import { comparableRecipient } from "./sharePasswords";

// ↔ Android ui/SharePasswords.kt ↔ iOS UI/SharePasswords.swift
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
