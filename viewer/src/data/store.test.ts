import { afterEach, describe, expect, it } from "vitest";
import { resetArchive } from "~/test/archive";
import { getSnapshot, getVersion, setDatasetState, subscribe } from "./store";

afterEach(() => resetArchive());

describe("the store", () => {
  it("hands out one frozen snapshot per key and bumps a version on every write", () => {
    const before = getVersion();
    expect(getSnapshot("records")).toEqual({ status: "idle" });

    setDatasetState("records", { status: "ready", rows: [{ id: "1" }] });
    const snapshot = getSnapshot("records");

    expect(snapshot.status).toBe("ready");
    expect(Object.isFrozen(snapshot)).toBe(true);
    // Identity is stable between writes — useSyncExternalStore depends on it.
    expect(getSnapshot("records")).toBe(snapshot);
    expect(getVersion()).toBeGreaterThan(before);
  });

  it("notifies subscribers until they unsubscribe", () => {
    let seen = 0;
    const unsubscribe = subscribe(() => {
      seen += 1;
    });

    setDatasetState("records", { status: "loading" });
    setDatasetState("documents", { status: "loading" });
    expect(seen).toBe(2);

    unsubscribe();
    setDatasetState("records", { status: "ready", rows: [] });
    expect(seen).toBe(2);
  });

  it("keeps keys apart", () => {
    setDatasetState("records", { status: "ready", rows: [{ id: "1" }] });
    expect(getSnapshot("documents")).toEqual({ status: "idle" });
  });
});
