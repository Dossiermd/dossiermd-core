import { promisify } from "node:util";
import { execFile } from "node:child_process";
import { existsSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { beforeAll, describe, expect, it } from "vitest";
import { BOOT_PROTOCOL, type BootPayload, type ShardPayload } from "~/data/contract";
import { FIXTURES } from "~/test/fixtures";

/**
 * The dev pipeline emits the REAL protocol, not a convenient approximation — so this runs
 * `build-fixture-shards.mjs` and reads its output the way a browser would: strip the
 * delivery wrapper, undo the JS-only escapes, parse.
 *
 * It lives beside the script (not under `src/`) because it uses Node APIs, and `src/` is
 * typechecked as browser-only code — the same reason `vite.config.ts` and `build/` sit
 * outside it.
 */
// Vitest runs with this package as its root (see vitest.config.ts).
const root = process.cwd();
const devData = (relative: string) => join(root, "dev-data", relative);

/** Undo the two escapes the wrapper applies. `<\!--` is a JavaScript escape (JS drops the
 *  unknown backslash; JSON would reject it), so it must go before JSON.parse — the same
 *  dance `tests/test_viewer_emit.py shard_payload` does. */
function shardPayload(text: string, key: string, part = 0): unknown {
  const prefix =
    "window.__DMD_DELIVER__=window.__DMD_DELIVER__||[];" +
    `window.__DMD_DELIVER__.push([${JSON.stringify(key)},${part},`;
  expect(text.startsWith(prefix)).toBe(true);
  expect(text.endsWith("]);")).toBe(true);
  const body = text.slice(prefix.length, -"]);".length);
  return JSON.parse(body.replaceAll("<\\!--", "<!--").replaceAll("<\\/", "</"));
}

beforeAll(async () => {
  await promisify(execFile)(process.execPath, [join(root, "scripts/build-fixture-shards.mjs")], {
    encoding: "utf8",
  });
}, 30_000);

describe("the fixture shard pipeline", () => {
  it("emits the exporter's schema (6) with canonical lanes and the exact supported registry snapshot", () => {
    const boot = shardPayload(readFileSync(devData("viewer/data/boot.js"), "utf8"), "boot") as BootPayload;
    expect(boot.manifest.schema_version).toBe(6);
    expect(boot.manifest.measurement_units).toEqual(JSON.parse(readFileSync(join(root,"../tests/fixtures/measurement_registry_v1.json"),"utf8")));
    const payload = shardPayload(readFileSync(devData("viewer/data/measurements-000.js"), "utf8"), "measurements") as ShardPayload;
    expect(payload.rows[0]).toMatchObject({ canonical_status: "ready", canonical_version: 1, canonical_unit: "mmol/L" });
    const original = payload.rows[0] as { value: number; canonical_value: number };
    expect(original.canonical_value).toBe(original.value);
  });
  it("writes a boot payload that indexes every dataset", () => {
    const boot = shardPayload(readFileSync(devData("viewer/data/boot.js"), "utf8"), "boot") as BootPayload;

    expect(boot.boot_protocol).toBe(BOOT_PROTOCOL);
    expect(boot.manifest.format).toBe("dossiermd.archive.v2");
    expect(boot.viewer_context?.user.display_name).toBe("Maya Rivera");
    expect(boot.datasets).toHaveLength(Object.keys(FIXTURES).length);

    for (const entry of boot.datasets) {
      const rows = FIXTURES[entry.key as keyof typeof FIXTURES];
      expect(entry.rows).toBe(rows.length);
      expect(entry.files).toEqual(rows.length ? [`${entry.key}-000.js`] : []);
    }
  });

  it("derives the manifest counts and the starred-hub titles from the data it wrote", () => {
    const boot = shardPayload(readFileSync(devData("viewer/data/boot.js"), "utf8"), "boot") as BootPayload;
    expect(boot.manifest.counts.records).toBe(FIXTURES.records.length);
    expect(boot.manifest.counts.photos).toBe(1);
    // `counts` describes `data/` — a viewer-DERIVED dataset has no file there, so counting
    // it would tell a reader their archive holds something it doesn't.
    expect(boot.manifest.counts.measurements_daily).toBeUndefined();
    expect(boot.manifest.counts.hub_data).toBeUndefined();
    expect(boot.manifest.counts.hubs).toBe(FIXTURES.hubs.length);
    // The stale favourite isn't offered; the real one is, with its title.
    expect(Object.keys(boot.favorite_hub_titles)).toEqual([FIXTURES.records[0].id]);
    expect(Object.values(boot.favorite_hub_titles)).toEqual(["Asthma"]);
  });

  it("records a span per sharded file so a window can skip files", () => {
    const boot = shardPayload(readFileSync(devData("viewer/data/boot.js"), "utf8"), "boot") as BootPayload;
    const measurements = boot.datasets.find((d) => d.key === "measurements")!;
    expect(measurements.spans).toEqual([
      { file: "measurements-000.js", start: "2020-06-01T09:00:00+00:00", end: "2026-07-20T20:45:00+00:00" },
    ]);
    expect(boot.datasets.find((d) => d.key === "records")!.spans).toBeUndefined();
  });

  it("cannot let a decrypted value close the script tag", () => {
    const raw = readFileSync(devData("viewer/data/events-000.js"), "utf8");
    expect(raw).not.toContain("</script>");
    expect(raw).toContain("<\\/script>");
    expect(raw).toContain("<\\!--");

    const payload = shardPayload(raw, "events") as ShardPayload;
    const notes = (payload.rows as { notes: string | null }[]).map((r) => r.notes);
    expect(notes).toContain('Second dose </script><!-- "after" the first.');
  });

  it("lays the archive's files out where the rows point", () => {
    for (const doc of FIXTURES.documents) {
      // A pending/removed file rides as its row alone; there is nothing to lay out.
      if (doc.file_path) expect(existsSync(devData(doc.file_path))).toBe(true);
    }
    // Opaque UUID names: `photos/<member UUID>.<safe suffix>`, never the person's slug.
    expect(existsSync(devData(`photos/${FIXTURES.members[0].id}.png`))).toBe(true);
  });
});
