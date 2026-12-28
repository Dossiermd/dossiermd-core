// The shared model of the emergency card. The same fixture is read by Android
// `EmergencyCardVectorsTest.kt` and iOS `EmergencyCardVectorsTests.swift`.
import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import {
  birthIdentityLine, buildEmergencyCard, dialLink, emergencyContactChange, emergencyShareable, emergencyText, oneLine,
  type EmergencySources,
} from "./emergencyCard";
import type { ReadState } from "./readState";

const vectors = JSON.parse(readFileSync("../tests/fixtures/emergency_card_vectors.json", "utf8"));
const bracketed = (value: string) => `[${value}]`;
const format = { date: bracketed, time: bracketed, today: vectors.today };

function read<T>(state: string, value: T): ReadState<T> {
  if (state === "pending") return { state: "pending" };
  return state === "unavailable" || state === "incomplete" ? { state: "unavailable" } : { state: "known", value };
}

function card(vector: (typeof vectors.cases)[number]) {
  const person = vectors.members.find((m: { id: string }) => m.id === vector.member);
  const sources: EmergencySources = {
    records: read(vector.records, vectors.records),
    medications: read(vector.medications, vectors.medications),
    contacts: vector.contacts === "off" ? null
      : read(vector.contacts, { items: vectors.contacts, complete: vector.contacts !== "partial" }),
    savedCopy: vector.saved_copy,
    recordsIncomplete: vector.records === "incomplete",
    privateLeftOut: vector.private_left_out,
  };
  return buildEmergencyCard(person, sources, format);
}

describe("the emergency card model", () => {
  for (const vector of vectors.cases) {
    it(vector.name, () => {
      const built = card(vector);
      expect(emergencyText(built).split("\n")).toEqual(vector.text);
      expect(emergencyShareable(built)).toBe(vector.shareable);
      expect(built.includesPrivate).toBe(vector.includes_private);
      expect(emergencyText(built)).not.toContain("ICE-EXTRA-SECRET");
      expect(emergencyText(built)).not.toMatch(/\bage\b|years old|\d+y\b/i);
    });
  }

  it("writes free text on one line and drops marks that reorder it", () => {
    for (const { in: raw, out } of vectors.one_line) expect(oneLine(raw)).toBe(out);
  });

  it("links only plain phone numbers", () => {
    for (const { in: raw, out } of vectors.dial_links) expect(dialLink(raw), raw).toBe(out);
  });

  it("sends only what the emergency contact switch changed", () => {
    for (const { name, roles, marked, relationship, out } of vectors.contact_changes) {
      expect(emergencyContactChange(roles ? { roles } : undefined, marked, relationship), name).toEqual(out);
    }
  });

  it("writes the recorded birth, never an age", () => {
    for (const { out, ...person } of vectors.birth_lines) expect(birthIdentityLine(person, bracketed)).toBe(out);
  });
});
