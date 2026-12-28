import { describe, expect, it } from "vitest";
import { equalBytes } from "./envelope";
import { EXPERIMENTS, createFamilies, emptyState, encryptRecord, family, isReady, runExperiment } from "./experiments";

async function readyState() {
  let s = emptyState();
  expect(isReady(s)).toBe(false);
  s = createFamilies(s);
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
      expect.arrayContaining(["in-place", "other-family", "other-record", "flip", "swap", "relabel", "change-keys"]),
    );
  });
});

describe("experiment details", () => {
  it("moving to another family fails on the key alone and on the context alone", async () => {
    const r = await runExperiment("other-family", await readyState());
    expect(r.checks.map((c) => c.word)).toEqual(["Fails", "Fails"]);
    expect(r.trace?.step).toBe("tag-failed");
  });

  it("changing any byte fails, wherever it is", async () => {
    const s = await readyState();
    for (const index of [0, 1, 2, 4, 16, s.record!.blobs.title.length - 1]) {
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

  it("a private label takes the private key, and the standard key does not open it either", async () => {
    const r = await runExperiment("relabel", await readyState());
    expect(r.trace).toMatchObject({ step: "tag-failed", slot: 2 });
    expect(r.checks.map((c) => c.word)).toEqual(["Fails"]);
  });

  it("a key change re-encrypts Family A only and raises its key epoch", async () => {
    const s = await readyState();
    const r = await runExperiment("change-keys", s);
    const next = r.state!;
    expect(family(next, "A").keys.epoch).toBe(2);
    expect(equalBytes(family(next, "A").keys.standard, family(s, "A").keys.standard)).toBe(false);
    expect(family(next, "B")).toBe(family(s, "B"));
    expect(equalBytes(next.record!.blobs.title, s.record!.blobs.title)).toBe(false);
    expect(r.trace?.plaintext).toBe("Asthma");
    expect(r.checks.map((c) => c.word)).toEqual(["Fails", "Decrypts", "Unchanged"]);
    expect((await runExperiment("in-place", next)).outcome).toBe("decrypts");
    expect((await runExperiment("other-family", next)).outcome).toBe("fails");
  });
});
