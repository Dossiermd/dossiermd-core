import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { renderDicomToPng } from "./dicom";

vi.mock("./dicom", () => ({ renderDicomToPng: vi.fn(async () => new Blob(["page"])) }));

class FakeWorker {
  static made: FakeWorker[] = [];
  sent: Blob[] = [];
  onmessage!: (ev: { data: Blob | null | "ready" }) => void;
  onerror!: () => void;
  terminate = vi.fn();
  constructor() { FakeWorker.made.push(this); }
  postMessage(file: Blob) { this.sent.push(file); }
}

beforeEach(() => {
  vi.resetModules();
  vi.mocked(renderDicomToPng).mockClear();
  FakeWorker.made = [];
});
afterEach(() => vi.unstubAllGlobals());

it("draws one file at a time in one shared worker, skipping cancelled ones", async () => {
  vi.stubGlobal("Worker", FakeWorker);
  vi.stubGlobal("OffscreenCanvas", class {});
  const { renderDicom } = await import("./dicomRender");
  const files = ["a", "b", "c"].map((text) => new Blob([text]));
  const cancelled = new AbortController();
  const first = renderDicom(files[0]);
  const second = renderDicom(files[1], cancelled.signal);
  const third = renderDicom(files[2]);
  const [worker] = FakeWorker.made;
  expect(worker.sent).toEqual([files[0]]);
  cancelled.abort();
  worker.onmessage({ data: null });
  expect(worker.sent).toEqual([files[0], files[2]]);
  const image = new Blob(["third"]);
  worker.onmessage({ data: image });
  expect(await first).toBeNull();
  expect(await second).toBeNull();
  expect(await third).toBe(image);
  expect(FakeWorker.made).toHaveLength(1);
  expect(renderDicomToPng).not.toHaveBeenCalled();
});

it("draws in the page when the worker can't run, waiting files included", async () => {
  vi.stubGlobal("Worker", FakeWorker);
  vi.stubGlobal("OffscreenCanvas", class {});
  const { renderDicom } = await import("./dicomRender");
  const waiting = [renderDicom(new Blob(["a"])), renderDicom(new Blob(["b"]))];
  FakeWorker.made[0].onerror();
  for (const image of await Promise.all(waiting)) expect(await image!.text()).toBe("page");
  expect(await (await renderDicom(new Blob(["b"])))!.text()).toBe("page");
  expect(FakeWorker.made).toHaveLength(1);
});

it("gives up on a stuck file and draws the next in a new worker", async () => {
  vi.useFakeTimers();
  try {
    vi.stubGlobal("Worker", FakeWorker);
    vi.stubGlobal("OffscreenCanvas", class {});
    const { renderDicom } = await import("./dicomRender");
    const next = new Blob(["b"]);
    const stuck = expect(renderDicom(new Blob(["a"]))).rejects.toThrow("too long");
    const second = renderDicom(next);
    const [first] = FakeWorker.made;
    await vi.advanceTimersByTimeAsync(60_000); // still loading: no file is stuck yet
    expect(first.terminate).not.toHaveBeenCalled();
    first.onmessage({ data: "ready" });
    await vi.advanceTimersByTimeAsync(30_000);
    await stuck;
    await vi.advanceTimersByTimeAsync(1);
    const fresh = FakeWorker.made[1];
    expect(first.terminate).toHaveBeenCalled();
    expect(fresh.sent).toEqual([next]);
    fresh.onmessage({ data: next });
    expect(await second).toBe(next);
    expect(vi.getTimerCount()).toBe(0);
  } finally {
    vi.useRealTimers();
  }
});

it("does not take time asleep for a stuck drawing", async () => {
  vi.useFakeTimers();
  try {
    vi.stubGlobal("Worker", FakeWorker);
    vi.stubGlobal("OffscreenCanvas", class {});
    const { renderDicom } = await import("./dicomRender");
    const image = new Blob(["a"]);
    const drawn = renderDicom(image);
    const [worker] = FakeWorker.made;
    worker.onmessage({ data: "ready" });
    vi.setSystemTime(Date.now() + 3_600_000);
    await vi.advanceTimersToNextTimerAsync(); // the first timer to fire on waking
    expect(worker.terminate).not.toHaveBeenCalled();
    worker.onmessage({ data: image });
    expect(await drawn).toBe(image);
  } finally {
    vi.useRealTimers();
  }
});

it("never draws a file whose second try is cancelled when the first gets stuck", async () => {
  vi.useFakeTimers();
  try {
    vi.stubGlobal("Worker", FakeWorker);
    vi.stubGlobal("OffscreenCanvas", class {});
    const { renderDicom } = await import("./dicomRender");
    const again = new AbortController();
    const first = renderDicom(new Blob(["a"])).catch(() => again.abort());
    const second = renderDicom(new Blob(["a"]), again.signal);
    FakeWorker.made[0].onmessage({ data: "ready" });
    await vi.advanceTimersByTimeAsync(30_001);
    await first;
    expect(await second).toBeNull();
    expect(FakeWorker.made[1].sent).toEqual([]);
  } finally {
    vi.useRealTimers();
  }
});

it("draws waiting files in the page when no new worker can start after a stuck one", async () => {
  vi.useFakeTimers();
  try {
    vi.stubGlobal("Worker", FakeWorker);
    vi.stubGlobal("OffscreenCanvas", class {});
    const { renderDicom } = await import("./dicomRender");
    const stuck = expect(renderDicom(new Blob(["a"]))).rejects.toThrow("too long");
    const second = renderDicom(new Blob(["b"]));
    FakeWorker.made[0].onmessage({ data: "ready" });
    vi.stubGlobal("Worker", class { constructor() { throw new Error("refused"); } });
    await vi.advanceTimersByTimeAsync(30_000);
    await stuck;
    expect(await (await second)!.text()).toBe("page");
  } finally {
    vi.useRealTimers();
  }
});

it("draws in the page when a worker has no canvas", async () => {
  vi.stubGlobal("Worker", FakeWorker);
  const { renderDicom } = await import("./dicomRender");
  expect(await (await renderDicom(new Blob(["a"])))!.text()).toBe("page");
  expect(FakeWorker.made).toHaveLength(0);
});
