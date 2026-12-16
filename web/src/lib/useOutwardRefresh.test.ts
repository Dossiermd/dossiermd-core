/** The automatic emergency pass (ADR-0061): keys only against an approval this
 *  device checks, for the connection's other family as the device knows it; a refusal makes
 *  nothing, prepares no copy and is not retried until the next pass. */
import { beforeEach, describe, expect, it, vi } from "vitest";

const calls = vi.hoisted(() => ({
  outwardPending: vi.fn(),
  listBreakGlassGrants: vi.fn(),
  listConnections: vi.fn(),
  rekeyEmergencyGrant: vi.fn(),
  prepareEmergencySnapshot: vi.fn(),
  prepareScheduleRun: vi.fn(),
}));
vi.mock("./api", () => ({ api: calls }));
vi.mock("./vaultCustody", () => ({ holdsPrivateFamilyKey: async () => false }));
vi.mock("./outwardFlows", () => ({
  familySealsOutward: async () => true,
  rekeyEmergencyGrant: calls.rekeyEmergencyGrant,
  prepareEmergencySnapshot: calls.prepareEmergencySnapshot,
  prepareScheduleRun: calls.prepareScheduleRun,
}));

import { OUTWARD_REFRESH_INTERVAL_MS, resetOutwardRefresh, runOutwardRefresh } from "./useOutwardRefresh";

const FAMILY = "fam-1";
const owner = { id: "user-1", email: "owner@example.test" };
const grant = { id: "grant-1", connection_id: "conn-1", can_set_keys: true };

beforeEach(() => {
  resetOutwardRefresh();
  for (const fn of Object.values(calls)) fn.mockReset();
  calls.outwardPending.mockResolvedValue({ schedules: [], emergency: [{ grant_id: "grant-1", reason: "rekey_required" }] });
  calls.listBreakGlassGrants.mockResolvedValue([grant]);
  calls.listConnections.mockResolvedValue([{ id: "conn-1", other_family_id: "fam-other" }]);
  calls.rekeyEmergencyGrant.mockResolvedValue(grant);
  calls.prepareEmergencySnapshot.mockResolvedValue(undefined);
});

describe("the automatic emergency pass", () => {
  it("rekeys in automatic mode against the connection's other family, then prepares the copy", async () => {
    expect(await runOutwardRefresh(FAMILY, 0, owner)).toEqual({ prepared: 1, failed: 0 });
    expect(calls.rekeyEmergencyGrant).toHaveBeenCalledWith({
      familyId: FAMILY,
      grant,
      owner,
      mode: { kind: "automatic", connectionFamilyId: "fam-other" },
    });
    // The signed-in login is passed so the snapshot prepare is checked against the remembered epoch.
    expect(calls.prepareEmergencySnapshot).toHaveBeenCalledWith(FAMILY, "grant-1", null, owner.id);
  });

  it("a refused check prepares nothing and is not tried again before the next pass", async () => {
    calls.rekeyEmergencyGrant.mockRejectedValue(new Error("emergency approval refused: contact_key"));
    expect(await runOutwardRefresh(FAMILY, 0, owner)).toEqual({ prepared: 0, failed: 1 });
    expect(calls.prepareEmergencySnapshot).not.toHaveBeenCalled();
    expect(await runOutwardRefresh(FAMILY, OUTWARD_REFRESH_INTERVAL_MS - 1, owner)).toEqual({ prepared: 0, failed: 0 });
    expect(calls.rekeyEmergencyGrant).toHaveBeenCalledTimes(1);
  });

  it("skips a grant this login may not key", async () => {
    calls.listBreakGlassGrants.mockResolvedValue([{ ...grant, can_set_keys: false }]);
    await runOutwardRefresh(FAMILY, 0, owner);
    expect(calls.rekeyEmergencyGrant).not.toHaveBeenCalled();
    expect(calls.listConnections).not.toHaveBeenCalled();
    expect(calls.prepareEmergencySnapshot).not.toHaveBeenCalled();
  });
});
