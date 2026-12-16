import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { bootWith, fixtureBoot, resetArchive } from "~/test/archive";
import { DATASET_KEYS, type DeliverEntry } from "./contract";
import {
  SHARD_TIMEOUT_MS,
  datasetState,
  drainDeliverQueue,
  ensureDataset,
  getBoot,
  getBootState,
  ingest,
  rangeDelivered,
} from "./loader";

const rows = (...values: string[]) => ({ rows: values.map((title) => ({ title })) });
const injected = () => [...document.head.querySelectorAll("script[src^='viewer/data/']")];

beforeEach(() => resetArchive());
afterEach(() => {
  vi.useRealTimers();
  resetArchive();
});

describe("the delivery queue", () => {
  it("drains what index.html primed, then swallows later pushes live", () => {
    const queue: DeliverEntry[] = [
      ["boot", 0, fixtureBoot()],
      ["records", 0, rows("Asthma")],
    ];
    window.__DMD_DELIVER__ = queue;

    drainDeliverQueue();

    expect(getBoot().boot_protocol).toBe(1);
    expect(Array.isArray(window.__DMD_DELIVER__)).toBe(false);
    // A shard script that runs after the app booted must still land.
    window.__DMD_DELIVER__!.push?.(["members", 0, rows("Maya")]);
    expect(datasetState("members").rows).toHaveLength(1);
  });

  it("is idempotent — a second drain neither re-ingests nor replaces the sink", () => {
    window.__DMD_DELIVER__ = [["records", 0, rows("Asthma", "Eczema")]];
    drainDeliverQueue();
    const sink = window.__DMD_DELIVER__;
    drainDeliverQueue();
    expect(window.__DMD_DELIVER__).toBe(sink);
    expect(datasetState("records").rows).toHaveLength(2);
  });

  it("ignores malformed deliveries rather than throwing at page load", () => {
    ingest(["records", 0, null] as unknown as DeliverEntry);
    ingest(["records"] as unknown as DeliverEntry);
    expect(datasetState("records").status).toBe("idle");
  });
});

describe("boot", () => {
  it.each([{}, { intake_submissions: "not_authorized" as const }])("preserves schema-4 omissions %j with empty intake and protocol 1", async (omissions) => {
    const boot = fixtureBoot({}, new Set(["intake_submissions"]));
    boot.manifest = { ...boot.manifest, schema_version: 4, dataset_omissions: omissions };
    ingest(["boot", 0, boot]);
    await ensureDataset("intake_submissions");
    expect(getBoot().boot_protocol).toBe(1);
    expect(getBoot().manifest.dataset_omissions).toEqual(omissions);
    expect(getBoot().manifest.counts.intake_submissions).toBe(0);
    expect(getBoot().datasets.find((d) => d.key === "intake_submissions")).toMatchObject({ rows: 0, files: [] });
    expect(datasetState("intake_submissions")).toMatchObject({ status: "ready", rows: [] });
    expect(injected()).toHaveLength(0);
  });

  it("keeps schema-3 archives with no omission metadata readable", async () => {
    const boot = fixtureBoot({}, new Set(["intake_submissions"]));
    expect(boot.manifest.schema_version).toBe(3);
    ingest(["boot", 0, boot]);
    await ensureDataset("intake_submissions");
    expect(getBoot().manifest.dataset_omissions).toBeUndefined();
    expect(datasetState("intake_submissions")).toMatchObject({ status: "ready", rows: [] });
  });
  it("explains a missing boot payload instead of rendering nothing", () => {
    expect(getBootState().status).toBe("missing");
    expect(() => getBoot()).toThrow(/archive looks incomplete/);
  });

  it("reports a protocol it doesn't speak as a mismatch, not a crash", () => {
    ingest(["boot", 0, { ...fixtureBoot(), boot_protocol: 99 }]);
    expect(getBootState()).toEqual({ status: "mismatch", protocol: 99 });
    expect(() => getBoot()).toThrow(/boot protocol 99/);
  });
});

describe("ensureDataset", () => {
  it("concatenates parts in file order, whatever order they arrive in", async () => {
    ingest([
      "boot",
      0,
      bootWith([{ key: "records", rows: 3, files: ["records-000.js", "records-001.js"] }]),
    ]);
    const loading = ensureDataset("records");
    expect(datasetState("records").status).toBe("loading");
    expect(injected().map((s) => s.getAttribute("src"))).toEqual([
      "viewer/data/records-000.js",
      "viewer/data/records-001.js",
    ]);

    ingest(["records", 1, rows("Eczema")]);
    ingest(["records", 0, rows("Asthma", "Penicillin")]);
    await loading;

    const state = datasetState("records");
    expect(state.status).toBe("ready");
    expect(state.rows).toEqual([
      { title: "Asthma" },
      { title: "Penicillin" },
      { title: "Eczema" },
    ]);
    expect(state.truncated).toBe(false);
  });

  it("hands two callers the same in-flight load", () => {
    ingest(["boot", 0, bootWith([{ key: "records", rows: 1, files: ["records-000.js"] }])]);
    const first = ensureDataset("records");
    const second = ensureDataset("records");
    expect(second).toBe(first);
    expect(injected()).toHaveLength(1);
  });

  it("injects nothing the second time round", async () => {
    ingest(["boot", 0, bootWith([{ key: "records", rows: 1, files: ["records-000.js"] }])]);
    const loading = ensureDataset("records");
    ingest(["records", 0, rows("Asthma")]);
    await loading;

    await ensureDataset("records");
    expect(injected()).toHaveLength(1);
    expect(datasetState("records").rows).toHaveLength(1);
  });

  it("settles immediately for a dataset the archive has no rows for", async () => {
    ingest(["boot", 0, bootWith([{ key: "records", rows: 0, files: [] }])]);
    await ensureDataset("records");
    expect(datasetState("records")).toMatchObject({ status: "ready", rows: [] });
    expect(injected()).toHaveLength(0);
  });

  it("calls a key the archive doesn't carry missing", async () => {
    ingest(["boot", 0, bootWith([])]);
    await ensureDataset("journal_entries");
    expect(datasetState("journal_entries").status).toBe("missing");
  });

  it("is missing, not broken, when there is no boot payload at all", async () => {
    await ensureDataset("records");
    expect(datasetState("records").status).toBe("missing");
  });

  it("surfaces a shard file that cannot be read", async () => {
    ingest(["boot", 0, bootWith([{ key: "records", rows: 1, files: ["records-000.js"] }])]);
    const loading = ensureDataset("records");
    injected()[0].dispatchEvent(new Event("error"));
    await loading;

    const state = datasetState("records");
    expect(state.status).toBe("error");
    expect(state.error).toMatch(/records-000\.js could not be read/);
  });

  it("gives up after the timeout rather than spinning forever", async () => {
    vi.useFakeTimers();
    ingest(["boot", 0, bootWith([{ key: "records", rows: 1, files: ["records-000.js"] }])]);
    const loading = ensureDataset("records");
    vi.advanceTimersByTime(SHARD_TIMEOUT_MS + 1);
    await loading;
    expect(datasetState("records").error).toMatch(/did not load within 10s/);
  });
});

describe("windowed loads", () => {
  const sharded = () =>
    bootWith([
      {
        key: "measurements",
        rows: 2,
        files: ["measurements-000.js", "measurements-001.js"],
        spans: [
          { file: "measurements-000.js", start: "2026-01-01", end: "2026-01-31" },
          { file: "measurements-001.js", start: "2026-06-01", end: "2026-06-30" },
        ],
      },
    ]);

  it("loads only the shards the window crosses, and says the rows are partial", async () => {
    ingest(["boot", 0, sharded()]);
    const loading = ensureDataset("measurements", { start: "2026-06-10", end: "2026-06-20" });
    expect(injected().map((s) => s.getAttribute("src"))).toEqual([
      "viewer/data/measurements-001.js",
    ]);
    ingest(["measurements", 1, rows("june")]);
    await loading;

    expect(datasetState("measurements")).toMatchObject({ status: "ready", truncated: true });
  });

  it("widening the window loads the shard it skipped before", async () => {
    ingest(["boot", 0, sharded()]);
    const first = ensureDataset("measurements", { start: "2026-06-10" });
    ingest(["measurements", 1, rows("june")]);
    await first;

    const second = ensureDataset("measurements", { start: "2026-01-01" });
    ingest(["measurements", 0, rows("january")]);
    await second;

    expect(datasetState("measurements")).toMatchObject({
      status: "ready",
      rows: [{ title: "january" }, { title: "june" }],
      truncated: false,
    });
  });

  it("says whether a window's shards are all in, whatever the status says", async () => {
    ingest(["boot", 0, sharded()]);
    const june = { start: "2026-06-10", end: "2026-06-20" };
    expect(rangeDelivered("measurements", june)).toBe(false);
    const loading = ensureDataset("measurements", june);
    ingest(["measurements", 1, rows("june")]);
    await loading;
    expect(rangeDelivered("measurements", june)).toBe(true);
    // "ready" is about the June load. January's shard never came, so a wider window's rows
    // are not the whole window yet.
    expect(datasetState("measurements").status).toBe("ready");
    expect(rangeDelivered("measurements", { start: "2026-01-01" })).toBe(false);
    // A dataset this archive doesn't carry is never "delivered".
    expect(rangeDelivered("records")).toBe(false);
  });

  it("loads everything when the spans don't cover every file", async () => {
    const boot = sharded();
    boot.datasets[0].spans = [{ file: "measurements-000.js", start: "2026-01-01", end: "2026-01-31" }];
    ingest(["boot", 0, boot]);

    ensureDataset("measurements", { start: "2026-06-10" });
    expect(injected()).toHaveLength(2);
  });

  it("loads everything when the archive recorded no spans at all", async () => {
    ingest([
      "boot",
      0,
      bootWith([
        { key: "measurements", rows: 2, files: ["measurements-000.js", "measurements-001.js"] },
      ]),
    ]);
    ensureDataset("measurements", { start: "2026-06-10" });
    expect(injected()).toHaveLength(2);
  });
});

describe("the fixture archive", () => {
  it("delivers every dataset the boot index promises", async () => {
    const boot = fixtureBoot();
    ingest(["boot", 0, boot]);
    expect(boot.datasets).toHaveLength(DATASET_KEYS.length);
    expect(boot.datasets.every((d) => d.rows > 0)).toBe(true);
  });
});

it("expands an in-flight window request before a complete report can settle", async () => {
  ingest(["boot",0,bootWith([{ key: "measurements", rows: 2, files: ["measurements-000.js","measurements-001.js"], spans: [
    { file: "measurements-000.js", start: "2026-07-01", end: "2026-07-01" },
    { file: "measurements-001.js", start: "2026-07-20", end: "2026-07-20" },
  ] }])]);
  const window = ensureDataset("measurements", { start: "2026-07-01", end: "2026-07-01" });
  const report = ensureDataset("measurements");
  ingest(["measurements",0,rows("early")]);
  await window;
  await Promise.resolve();
  expect(rangeDelivered("measurements")).toBe(false);
  expect(document.head.querySelector("script[src='viewer/data/measurements-001.js']")).not.toBeNull();
  ingest(["measurements",1,rows("latest-excluded")]);
  await report;
  expect(rangeDelivered("measurements")).toBe(true);
});

it("still reads schema3 archives without optional measurement metadata", () => {
  const boot = fixtureBoot();
  ingest(["boot", 0, { ...boot, manifest: { ...boot.manifest, schema_version: 3 } }]);
  expect(getBootState().status).toBe("ready");
  expect(getBoot().manifest.schema_version).toBe(3);
  expect(getBoot().measurement_units).toBeUndefined();
});
