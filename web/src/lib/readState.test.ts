import { describe, expect, it } from "vitest";
import { allKnown, anyKnown, currentRead, mapReadState, readState, readPresentation, sectionReadError, readFailureMessage } from "@/lib/readState";
import { ApiError, NetworkError } from "@/lib/api";
import { anyKnown as iceAnyKnown, emergencyRead, mapEmergencyRead } from "@/components/EmergencyCard";

/**
 * A failed read must never be rendered as data: `(query.data ?? [])` turns "still
 * loading" and "the read failed" into "you have none", and the briefing then said "Nothing needs
 * you today" over reads that never answered. `readState` is the ONE conversion, and the ICE card's
 * `emergencyRead` is the same function under its old name.
 */
describe("readState", () => {
  it("is pending until the read answers, unavailable when it failed with nothing to show", () => {
    expect(readState({ isError: false, data: undefined }).state).toBe("pending");
    expect(readState({ isError: true, data: undefined }).state).toBe("unavailable");
  });

  it("is known when the read answered — empty included, because empty is then the truth", () => {
    expect(readState({ isError: false, data: [] })).toEqual({ state: "known", value: [] });
  });

  it("keeps data it already holds when a background refetch fails", () => {
    // Blanking a populated list on a failed refetch loses information we already hold.
    expect(readState({ isError: true, data: [1, 2] })).toEqual({ state: "known", value: [1, 2] });
  });

  it("selects from a known value only", () => {
    expect(readState({ isError: false, data: [1, 2, 3] }, (xs) => xs.length)).toEqual({
      state: "known",
      value: 3,
    });
    expect(readState({ isError: true, data: undefined as number[] | undefined }, (xs) => xs.length))
      .toEqual({ state: "unavailable" });
  });

  it("maps a known value and passes pending/unavailable through untouched", () => {
    expect(mapReadState({ state: "known", value: 2 }, (n) => n * 2)).toEqual({
      state: "known",
      value: 4,
    });
    expect(mapReadState<number, number>({ state: "pending" }, (n) => n * 2).state).toBe("pending");
    expect(mapReadState<number, number>({ state: "unavailable" }, (n) => n * 2).state).toBe(
      "unavailable",
    );
  });
});

describe("allKnown (the N-read gate)", () => {
  const known = { state: "known", value: [] } as const;
  const pending = { state: "pending" } as const;
  const unavailable = { state: "unavailable" } as const;

  it("is known only when every read is known", () => {
    expect(allKnown(known, known).state).toBe("known");
    expect(allKnown(known, pending).state).toBe("pending");
  });

  it("lets a failure outrank a pending read — the combination can never become known", () => {
    // TWIN: Android ReadFact.allKnown. "Still checking" would promise an answer that is not coming.
    expect(allKnown(pending, unavailable, known).state).toBe("unavailable");
  });

  it("is vacuously known with no reads, so a gate over an empty set never sticks on Checking", () => {
    expect(allKnown().state).toBe("known");
  });

  it("anyKnown is true as soon as one read landed", () => {
    expect(anyKnown(pending, unavailable)).toBe(false);
    expect(anyKnown(pending, known)).toBe(true);
  });
});

describe("the ICE card's names are the same functions", () => {
  it("re-exports readState / mapReadState / anyKnown with the behaviour unchanged", () => {
    expect(emergencyRead).toBe(readState);
    expect(mapEmergencyRead).toBe(mapReadState);
    expect(iceAnyKnown).toBe(anyKnown);
  });
});

// A read that DECIDES A WRITE must not act on cached data a failed re-read left behind.
describe("currentRead", () => {
  it.each(["intakes", "events", "privacy defaults"])("withholds %s writes over a retained empty list during and after refresh failure", () => {
    expect(currentRead({ data: [], isError: false, isFetching: true }).state).toBe("pending");
    expect(currentRead({ data: [], isError: true, isFetching: false }).state).toBe("unavailable");
    expect(currentRead({ data: [], isError: false, isFetching: false }).state).toBe("known");
  });
  it("currentReadIsUnavailableOverCachedDataAfterAFailedReRead", () => {
    expect(currentRead({ isError: true, data: [1] })).toEqual({ state: "unavailable" });
    expect(currentRead({ isError: false, data: [1] })).toEqual({ state: "known", value: [1] });
    expect(currentRead({ isError: false, data: undefined })).toEqual({ state: "pending" });
  });
});

describe("readPresentation (twins: RetainedReadTest / RetainedReadTests)", () => {
  const at = 1792152000000;
  const id = "c2959ed8-d071-45dd-970b-ad3570aeeae6";
  it.each([[], [136], null])("retains a known %j with its original stamp", (data) => {
    const shown = readPresentation({ data, isError: true, error: new NetworkError(), dataUpdatedAt: at, isFetching: true });
    expect(shown).toEqual({ fact: { state: "known", value: data }, failure: { kind: "connection" }, refreshing: true, succeededAt: at });
  });
  it("distinguishes initial failure, pending and live empty success", () => {
    expect(readPresentation({ data: undefined, isError: false }).fact.state).toBe("pending");
    const failed = readPresentation({ data: undefined, isError: true, error: new ApiError(500, "PRIVATE NOTE", undefined, true, id) });
    expect(failed.fact.state).toBe("unavailable");
    expect(failed.failure).toEqual({ kind: "server", requestId: id });
    expect(failed.succeededAt).toBeUndefined();
    expect(readPresentation({ data: [], isError: false, dataUpdatedAt: at }).failure).toBeUndefined();
    expect(readPresentation({ data: [], isError: false }).succeededAt).toBeUndefined();
  });
  it.each([403, 404, 410])("clears even empty/null baselines and stamps on JSON %i", (status) => {
    for (const data of [[136], [], null]) {
      const shown = readPresentation({ data, isError: true, error: new ApiError(status, "PRIVATE NOTE", undefined, true, id), dataUpdatedAt: at });
      expect(shown.fact.state).toBe("unavailable");
      expect(shown.succeededAt).toBeUndefined();
    }
  });
  it.each([new ApiError(403, "proxy", undefined, false), new ApiError(409, "measurement_data_unreadable", undefined, true), new SyntaxError("PRIVATE NOTE")])("retains baseline for a nonauthoritative failure", (error) => {
    expect(readPresentation({ data: [136], isError: true, error, dataUpdatedAt: at }).fact).toEqual({ state: "known", value: [136] });
  });
  it("keeps the first-read sentence and reason copy paired", () => {
    expect(sectionReadError("your readings")).toBe("We can't tell you about your readings yet — this didn't load. Nothing has been lost.");
    expect(readFailureMessage({ kind: "connection" })).toBe("Couldn't reach DossierMD. Check your connection and try again.");
    expect(readFailureMessage({ kind: "server" })).toBe("DossierMD couldn't load this information. Try again.");
    expect(readFailureMessage({ kind: "unavailable" })).toBe("This information couldn't be loaded. Try again.");
    expect(readFailureMessage({ kind: "denied" })).toBe("You don't have access to this information.");
    expect(readFailureMessage({ kind: "removed" })).toBe("This information is no longer available.");
  });
});
