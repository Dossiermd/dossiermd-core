import { expect, it, vi } from "vitest";
import { OwnerAdmission } from "./ownerAdmission";

it("binds one primary attempt to a fresh receiving nonce and drops local proof", () => {
  const state = new OwnerAdmission();
  const ticket = state.begin()!;
  expect(ticket.nonce).toMatch(/^[A-Za-z0-9_-]{43}$/);
  expect(state.begin()).toBeNull();
  expect(state.accept(ticket, { attempt_grant: "grant", expires_in: 300 })).toBe(true);
  expect(state.take()).toEqual({ preauth_nonce: ticket.nonce, attempt_grant: "grant" });
  expect(state.take()).toBeUndefined();
  state.clear();
  expect(state.begin()!.nonce).not.toBe(ticket.nonce);
});
it("ignores replies from a cancelled flow and refuses expired grants", () => {
  const state = new OwnerAdmission();
  const ticket = state.begin()!;
  state.clear();
  expect(state.accept(ticket, { attempt_grant: "stale", expires_in: 300 })).toBe(false);
  const next = state.begin()!;
  state.accept(next, { attempt_grant: "expired", expires_in: 300 });
  vi.spyOn(Date, "now").mockReturnValue(Date.now() + 300_000);
  expect(state.take()).toBeUndefined();
  vi.restoreAllMocks();
});
