import { describe, expect, it } from "vitest";
import { FIELDS, fieldError, variables } from "./generator";

const field = FIELDS.find((f) => f.id === "privateAddress")!;

describe("the server's private address", () => {
  it.each(["192.168.1.20", "10.0.0.5", "172.16.0.1", "172.31.255.1", "100.64.0.1", "100.127.3.4"])(
    "accepts %s",
    (address) => expect(fieldError(field, address, {})).toBeNull(),
  );

  it.each(["0.0.0.0", "203.0.113.7", "172.15.0.1", "172.32.0.1", "100.63.0.1", "100.128.0.1", "192.169.1.1"])(
    "refuses %s, which could put the server on the internet",
    (address) => {
      expect(fieldError(field, address, {})).toMatch(/not private/);
      expect(variables({ privateAddress: address }).privateAddress).toBe("<private address>");
    },
  );
});
