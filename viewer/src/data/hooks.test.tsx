import { cleanup, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { bootWith, deliverFixtureArchive, resetArchive } from "~/test/archive";
import { MAYA, THEO } from "~/test/fixtures";
import { ingest } from "./loader";
import { useBoot, useBootState, useDataset, useDatasets, useMemberRows, useViewerContext } from "./hooks";

beforeEach(() => resetArchive());
afterEach(() => {
  cleanup();
  resetArchive();
});

describe("useDataset", () => {
  it("reads rows the archive already delivered", () => {
    deliverFixtureArchive();
    const { result } = renderHook(() => useDataset("records"));
    expect(result.current.status).toBe("ready");
    expect(result.current.rows.map((r) => r.title)).toContain("Asthma");
  });

  it("asks for the dataset on mount and re-renders when it lands", async () => {
    ingest(["boot", 0, bootWith([{ key: "records", rows: 1, files: ["records-000.js"] }])]);
    const { result } = renderHook(() => useDataset("records"));
    expect(result.current.status).toBe("loading");

    ingest(["records", 0, { rows: [{ title: "Asthma" }] }]);
    await waitFor(() => expect(result.current.status).toBe("ready"));
    expect(result.current.rows).toHaveLength(1);
  });

  it("reports a dataset this archive doesn't carry", async () => {
    ingest(["boot", 0, bootWith([])]);
    const { result } = renderHook(() => useDataset("journal_entries"));
    await waitFor(() => expect(result.current.status).toBe("missing"));
    expect(result.current.rows).toEqual([]);
  });
});

describe("useDatasets", () => {
  it("is ready only once every key has settled", async () => {
    deliverFixtureArchive();
    const { result } = renderHook(() => useDatasets(["records", "documents"]));
    await waitFor(() => expect(result.current.ready).toBe(true));
    expect(result.current.errors).toEqual([]);
  });
});

describe("useMemberRows", () => {
  it("narrows to one person, and keeps family-wide rows", () => {
    deliverFixtureArchive();
    const { result } = renderHook(() => useMemberRows("records", THEO));
    expect(result.current.rows.map((r) => r.title)).toEqual(["Eczema"]);

    const routines = renderHook(() => useMemberRows("workout_routines", THEO));
    // A routine has no member_id — it belongs to the whole family, so it stays.
    expect(routines.result.current.rows).toHaveLength(1);
  });

  it("null means everyone", () => {
    deliverFixtureArchive();
    const { result } = renderHook(() => useMemberRows("records", null));
    const owners = new Set(result.current.rows.map((r) => r.member_id));
    expect(owners).toEqual(new Set([MAYA, THEO]));
  });
});

describe("boot hooks", () => {
  it("expose the manifest and the export-time feature snapshot", () => {
    deliverFixtureArchive();
    const boot = renderHook(() => useBoot());
    const context = renderHook(() => useViewerContext());

    expect(boot.result.current?.manifest.format).toBe("dossiermd.archive.v2");
    expect(context.result.current?.hidden_features).toContain("travel");
    expect(context.result.current?.flags.cycle).toBe(false);
  });

  it("say why boot is unusable rather than throwing in a component", () => {
    ingest(["boot", 0, { boot_protocol: 42, datasets: [] }]);
    const { result } = renderHook(() => useBootState());
    expect(result.current).toEqual({ status: "mismatch", protocol: 42 });
  });
});
