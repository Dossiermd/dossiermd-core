import { describe, expect, it } from "vitest";
import { equalBytes } from "./envelope";
import { EXPERIMENTS, createFamilies, emptyState, encryptRecord, family, generateMaster, isReady, runExperiment } from "./experiments";

async function readyState() {
  let s = emptyState();
  expect(isReady(s)).toBe(false);
  s = generateMaster(s);
  s = await createFamilies(s);
  s = await encryptRecord(s, { title: "Asthma", body: "Inhaler as needed." });
  expect(isReady(s)).toBe(true);
  return s;
}

describe("the lab's answer key", () => {
  // Each experiment's stated answer is what its run actually produces.
  for (const def of EXPERIMENTS) {
    it(`${def.id}: ${def.expected}`, async () => {
      const s = await readyState();
      const r = await runExperiment(def.id, s);
      expect(r.outcome).toBe(def.expected);
      expect(Boolean(r.state)).toBe(def.changesState);
      expect(def.options.map((o) => o.value)).toContain(def.expected);
    });
  }

  it("covers the experiments the brief asks for", () => {
    expect(EXPERIMENTS.map((e) => e.id)).toEqual(
      expect.arrayContaining(["in-place", "other-family", "other-record", "flip", "rotate-master", "rotate-dek"]),
    );
  });
});

describe("experiment details", () => {
  it("moving to another family fails on the key alone and on the context alone", async () => {
    const r = await runExperiment("other-family", await readyState());
    expect(r.checks.map((c) => c.word)).toEqual(["Fails", "Fails"]);
    expect(r.trace?.attempts.at(-1)).toEqual({ framing: "legacy", key: "dek", ok: false });
  });

  it("changing any byte fails, wherever it is", async () => {
    const s = await readyState();
    for (const index of [0, 1, 12, 13, s.record!.blobs.title.length - 1]) {
      const r = await runExperiment("flip", s, { index, mask: 0xff });
      expect(r.outcome, `byte ${index}`).toBe("fails");
      expect(r.bytes[0].highlight).toBe(index);
    }
  });

  it("swapping two fields of one record fails: each column has its own context", async () => {
    const r = await runExperiment("swap", await readyState());
    expect(r.outcome).toBe("fails");
    expect(r.trace?.plaintext).toBeUndefined();
  });

  it("master-key rotation re-wraps both data keys and leaves the fields alone", async () => {
    const s = await readyState();
    const r = await runExperiment("rotate-master", s);
    const next = r.state!;
    expect(next.master!.generation).toBe(2);
    for (const label of ["A", "B"] as const) {
      expect(equalBytes(family(next, label).wrapped, family(s, label).wrapped)).toBe(false);
      expect(equalBytes(family(next, label).dek, family(s, label).dek)).toBe(true);
      expect(family(next, label).keyVersion).toBe(1);
    }
    expect(next.record!.blobs.title).toBe(s.record!.blobs.title);
    expect(r.trace?.plaintext).toBe("Asthma");
    expect(r.checks.map((c) => c.word)).toEqual(["Same", "Fails", "Identical"]);
    // The lab still works after it.
    expect((await runExperiment("in-place", next)).outcome).toBe("decrypts");
  });

  it("data-key rotation re-encrypts Family A only and bumps its key version", async () => {
    const s = await readyState();
    const r = await runExperiment("rotate-dek", s);
    const next = r.state!;
    expect(family(next, "A").keyVersion).toBe(2);
    expect(equalBytes(family(next, "A").dek, family(s, "A").dek)).toBe(false);
    expect(family(next, "B")).toBe(family(s, "B"));
    expect(equalBytes(next.record!.blobs.title, s.record!.blobs.title)).toBe(false);
    expect(r.trace?.plaintext).toBe("Asthma");
    expect(r.checks.map((c) => c.word)).toEqual(["Fails", "Decrypts", "Unchanged"]);
    expect((await runExperiment("in-place", next)).outcome).toBe("decrypts");
    expect((await runExperiment("other-family", next)).outcome).toBe("fails");
  });
});
