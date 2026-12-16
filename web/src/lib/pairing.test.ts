import { describe, expect, it } from "vitest";
import fixture from "../../../tests/fixtures/connection_codes_v1.json";
import { CONNECTION_COPY, pairingQrValue, parsePairingCode } from "./pairing";

// Twins: Android ui/PairingTest.kt ↔ iOS DossierMDTests/PairingTests.swift.
describe("connection code conformance", () => {
  for (const vector of fixture.vectors) {
    it(vector.name, () => expect(parsePairingCode(vector.input)).toBe(vector.expected));
  }
  it("encodes only the v1 code transport", () => {
    expect(pairingQrValue(fixture.canonical)).toBe(fixture.qr);
  });
  it("keeps every visible sentence identical across clients", () => {
    expect(CONNECTION_COPY).toEqual(fixture.copy);
  });
});
