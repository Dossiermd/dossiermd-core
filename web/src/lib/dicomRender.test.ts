import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { renderDicomToPng } from "./dicom";

vi.mock("./dicom", () => ({ renderDicomToPng: vi.fn(async () => new Blob(["page"])) }));

class FakeWorker {
  static made: FakeWorker[] = [];
  sent: { id: number; file: Blob }[] = [];
  onmessage!: (ev: { data: { id: number; image: Blob | null } }) => void;
  onerror!: () => void;
  terminate = vi.fn();
  constructor() { FakeWorker.made.push(this); }
  postMessage(msg: { id: number; file: Blob }) { this.sent.push(msg); }
}

beforeEach(() => {
  vi.resetModules();
  vi.mocked(renderDicomToPng).mockClear();
  FakeWorker.made = [];
});
afterEach(() => vi.unstubAllGlobals());

it("draws in one shared worker, matching answers to files", async () => {
  vi.stubGlobal("Worker", FakeWorker);
  vi.stubGlobal("OffscreenCanvas", class {});
  const { renderDicom } = await import("./dicomRender");
  const first = renderDicom(new Blob(["a"]));
  const second = renderDicom(new Blob(["b"]));
  const [worker] = FakeWorker.made;
  const image = new Blob(["second"]);
  worker.onmessage({ data: { id: worker.sent[1].id, image } });
  worker.onmessage({ data: { id: worker.sent[0].id, image: null } });
  expect(await second).toBe(image);
  expect(await first).toBeNull();
  expect(FakeWorker.made).toHaveLength(1);
  expect(renderDicomToPng).not.toHaveBeenCalled();
});

it("draws in the page when the worker can't run, waiting files included", async () => {
  vi.stubGlobal("Worker", FakeWorker);
  vi.stubGlobal("OffscreenCanvas", class {});
  const { renderDicom } = await import("./dicomRender");
  const waiting = renderDicom(new Blob(["a"]));
  FakeWorker.made[0].onerror();
  expect(await (await waiting)!.text()).toBe("page");
  expect(await (await renderDicom(new Blob(["b"])))!.text()).toBe("page");
  expect(FakeWorker.made).toHaveLength(1);
});

it("draws in the page when a worker has no canvas", async () => {
  vi.stubGlobal("Worker", FakeWorker);
  const { renderDicom } = await import("./dicomRender");
  expect(await (await renderDicom(new Blob(["a"])))!.text()).toBe("page");
  expect(FakeWorker.made).toHaveLength(0);
});
