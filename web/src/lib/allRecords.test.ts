import { afterEach, describe, expect, it, vi } from "vitest";
import { ALL_RECORDS_PAGE, ALL_RECORDS_TIMEOUT_MS, collectAllRecords } from "./allRecords";
import type { MedicalRecord } from "./types";

const rows = (count: number) => Array.from({ length: count }, (_, i) => ({ id: `r${i}` }) as MedicalRecord);
const pagesOf = (all: MedicalRecord[]) => vi.fn(async (limit: number, offset: number) => all.slice(offset, offset + limit));

afterEach(() => { vi.useRealTimers(); });

describe("collectAllRecords", () => {
  it("reads until a short page, including an empty one after an exact multiple", async () => {
    for (const [count, reads] of [[0, 1], [5, 1], [ALL_RECORDS_PAGE, 2], [ALL_RECORDS_PAGE + 1, 2], [2 * ALL_RECORDS_PAGE, 3]]) {
      const read = pagesOf(rows(count));
      expect(await collectAllRecords(read)).toHaveLength(count);
      expect(read).toHaveBeenCalledTimes(reads);
    }
  });

  it("keeps a row that repeats across pages once", async () => {
    const first = rows(ALL_RECORDS_PAGE);
    const read = vi.fn(async (_limit: number, offset: number) => (offset ? [first[0], { id: "last" } as MedicalRecord] : first));
    expect(await collectAllRecords(read)).toHaveLength(ALL_RECORDS_PAGE + 1);
  });

  it("starts again when a deletion moved the rows between two pages", async () => {
    let all = rows(ALL_RECORDS_PAGE + 2);
    const read = vi.fn(async (limit: number, offset: number) => {
      const page = all.slice(offset, offset + limit);
      if (read.mock.calls.length === 1) all = all.slice(1);
      return page;
    });
    const ids = (await collectAllRecords(read)).map((r) => r.id);
    expect(ids).toEqual(all.map((r) => r.id));
  });

  it("reads on past a page that is short because private entries were left out", async () => {
    // Every other row is private, the row two pages share included, and the last page is short.
    const isPrivate = (r: MedicalRecord) => Number.parseInt(r.id.slice(1), 10) % 2 === 1;
    const all = rows(2 * ALL_RECORDS_PAGE + 5);
    const at = (offset: number) => all.slice(offset, offset + ALL_RECORDS_PAGE);
    let leftOut = 0;
    const read = async (_limit: number, offset: number) => {
      if (at(offset).some(isPrivate)) leftOut++;
      return at(offset).filter((r) => !isPrivate(r));
    };
    expect(await collectAllRecords(read, undefined, () => leftOut)).toEqual(all.filter((r) => !isPrivate(r)));

    // The row the two pages share is private, and two rows are deleted before the second page.
    let calls = 0;
    const deleting = async (limit: number, offset: number) => {
      if (calls++ === 1) all.splice(0, 2);
      return read(limit, offset);
    };
    expect(await collectAllRecords(deleting, undefined, () => leftOut)).toEqual(all.filter((r) => !isPrivate(r)));
  });

  it("fails when the list never holds still", async () => {
    let next = 0;
    const read = async (limit: number) => Array.from({ length: limit }, () => ({ id: `n${next++}` }) as MedicalRecord);
    await expect(collectAllRecords(read)).rejects.toThrow("Records changed while they were being read");
  });

  it("fails as a whole when a later page fails", async () => {
    const read = vi.fn(async (limit: number, offset: number) => {
      if (offset) throw new Error("page 2");
      return rows(limit);
    });
    await expect(collectAllRecords(read)).rejects.toThrow("page 2");
  });

  it("stops between pages when the caller leaves", async () => {
    const caller = new AbortController();
    const read = vi.fn(async (limit: number) => { caller.abort(); return rows(limit); });
    await expect(collectAllRecords(read, caller.signal)).rejects.toHaveProperty("name", "AbortError");
    expect(read).toHaveBeenCalledTimes(1);
  });

  it("gives the whole read one deadline, and reports it as a failure", async () => {
    vi.useFakeTimers();
    const read = (_limit: number, _offset: number, signal: AbortSignal) =>
      new Promise<MedicalRecord[]>((_resolve, reject) => { signal.addEventListener("abort", () => reject(signal.reason)); });
    const outcome = expect(collectAllRecords(read)).rejects.toThrow("took too long");
    await vi.advanceTimersByTimeAsync(ALL_RECORDS_TIMEOUT_MS);
    await outcome;
  });
});
