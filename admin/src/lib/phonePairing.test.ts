import { expect, it } from "vitest";
import fixture from "../../../tests/fixtures/operator_pairing_v1.json";
import { phonePairingValue } from "./phonePairing";

it("writes the text the operator app reads", () => {
  for (const { value, ...pairing } of fixture.valid) {
    expect(phonePairingValue(pairing)).toBe(value);
  }
});
