import { describe, expect, it, vi } from "vitest";
import { ApiError, NetworkError } from "./api";
import * as auth from "./recentAuth";
import copy from "../../../tests/fixtures/recent_auth_v1.json";
const required = () => new ApiError(428, auth.RECENT_AUTH_REQUIRED, { code: "recent_auth_required", purpose: "bulk_egress" }, true);
function setup() {
  let owner = { sessionIdentity: 1, familyId: "family", serverOrigin: "https://example.com" };
  let now = 0;
  const proof = vi.fn<() => Promise<{
    step_up_token: string;
    expires_at: string;
  } | null>>(async () => ({ step_up_token: "receipt-sentinel", expires_at: new Date(now + 300000).toISOString() }));
  const controller = new auth.RecentAuthController({ getOwner: () => owner, now: () => now, requestProof: proof });
  return { controller, proof, switchOwner: (patch: Partial<typeof owner>) => { owner = { ...owner, ...patch }; }, advance: () => { now = 301000; } };
}
const action = { kind: "archive", familyId: "family", passphrase: "archive-secret", memberIds: ["m"] } as const;
describe("captured bulk action", () => {
  it("pins exact twin copy", () => { for (const [key, value] of Object.entries(copy))
    expect(auth[key as keyof typeof auth]).toBe(value); });
  it("proactively proves and reuses a matching unexpired receipt", async () => {
    const { controller, proof, advance } = setup();
    const perform = vi.fn(async () => "file");
    await controller.run(action, perform);
    await controller.run(action, perform);
    expect(proof).toHaveBeenCalledTimes(1);
    expect(perform.mock.calls[0]).toEqual(["receipt-sentinel", action, expect.any(Function)]);
    advance();
    await controller.run(action, perform);
    expect(proof).toHaveBeenCalledTimes(2);
  });
  it("cancel sends zero bulk requests", async () => {
    const { controller, proof } = setup();
    proof.mockResolvedValueOnce(null);
    const perform = vi.fn();
    await expect(controller.run(action, perform)).rejects.toThrow(auth.RECENT_AUTH_ACTION_CANCELLED);
    expect(perform).not.toHaveBeenCalled();
  });
  it("re-prompts once only for typed 428", async () => {
    const { controller, proof } = setup();
    const perform = vi.fn().mockRejectedValue(required());
    await expect(controller.run(action, perform)).rejects.toThrow(auth.RECENT_AUTH_REQUIRED);
    expect(proof).toHaveBeenCalledTimes(2);
    expect(perform).toHaveBeenCalledTimes(2);
  });
  it.each([400, 409, 429, 503])("does not replay bulk status %s", async (status) => {
    const { controller, proof } = setup();
    const perform = vi.fn().mockRejectedValue(new ApiError(status, "refused"));
    await expect(controller.run(action, perform)).rejects.toThrow("refused");
    expect(proof).toHaveBeenCalledTimes(1);
    expect(perform).toHaveBeenCalledTimes(1);
  });
  it.each([404, 405])("pre-A proof %s refuses without fallback", async (status) => {
    const { controller, proof } = setup();
    proof.mockRejectedValue(new ApiError(status, "missing"));
    const perform = vi.fn();
    await expect(controller.run(action, perform)).rejects.toThrow(auth.RECENT_AUTH_UNAVAILABLE);
    expect(perform).not.toHaveBeenCalled();
  });
  it("lost proof response never admits or replays", async () => {
    const { controller, proof } = setup();
    proof.mockRejectedValue(new NetworkError());
    const perform = vi.fn();
    await expect(controller.run(action, perform)).rejects.toBeInstanceOf(NetworkError);
    expect(perform).not.toHaveBeenCalled();
    expect(proof).toHaveBeenCalledTimes(1);
  });
  it.each([{ familyId: "other" }, { sessionIdentity: 2 }, { serverOrigin: "other" }])("drops late proof for changed owner %j", async (patch) => {
    const { controller, proof, switchOwner } = setup();
    proof.mockImplementationOnce(async () => { switchOwner(patch); return { step_up_token: "old", expires_at: new Date(300000).toISOString() }; });
    const perform = vi.fn();
    await expect(controller.run(action, perform)).rejects.toThrow(auth.RECENT_AUTH_ACTION_CANCELLED);
    expect(perform).not.toHaveBeenCalled();
  });
  it("fences late files but permits admitted reads beyond expiry", async () => {
    const { controller, switchOwner, advance } = setup();
    await controller.run(action, async (_token, captured, valid) => { advance(); expect(valid()).toBe(true); expect(captured).toEqual(action); });
    await expect(controller.run(action, async () => { switchOwner({ familyId: "other" }); })).rejects.toThrow(auth.RECENT_AUTH_ACTION_CANCELLED);
  });
  it("classifies status, code and purpose together", () => { expect(auth.isRecentAuthRequired(required())).toBe(true); expect(auth.isRecentAuthRequired(new ApiError(428, "wrong", { code: "recent_auth_required", purpose: "close" }))).toBe(false); });
});
it("never persists a receipt sentinel or publishes after owner disposal", async () => {
  const writes = vi.spyOn(Storage.prototype, "setItem");
  const history = vi.spyOn(window.history, "pushState");
  const { controller } = setup();
  let validAfter: () => boolean = () => true;
  await controller.run(action, async (token, _captured, valid) => { expect(token).toBe("receipt-sentinel"); validAfter = valid; });
  controller.ownerChanged();
  expect(validAfter()).toBe(false);
  expect(JSON.stringify(writes.mock.calls)).not.toContain("receipt-sentinel");
  expect(JSON.stringify(history.mock.calls)).not.toContain("receipt-sentinel");
  writes.mockRestore();
  history.mockRestore();
});
