import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { localSpeechAvailable } from "../lib/speech";

const transformers = {
  env: {
    fetch: undefined as typeof fetch | undefined,
    backends: { onnx: { wasm: { wasmPaths: undefined as unknown } } },
  },
  pipeline: vi.fn(),
  importedFetch: undefined as typeof fetch | undefined,
};

const origin = "http://localhost:3000";
const config = `${origin}/voice-models/org/model/config.json`;
const weights = `${origin}/voice-models/org/model/onnx/encoder_model.onnx`;
const wasm = `${origin}/assets/ort-fixture.wasm`;
let handleMessage: (event: MessageEvent) => Promise<void>;
let postMessage: ReturnType<typeof vi.fn>;

beforeEach(() => {
  vi.resetModules();
  transformers.pipeline.mockReset();
  transformers.env.backends.onnx.wasm.wasmPaths = "https://cdn.invalid/";
  // No weights/GPU in jsdom. Exercise the actual Worker handler and its fetch boundary;
  // the library stand-in uses the installed version's env.fetch hook and ORT's global fetch.
  vi.doMock("@huggingface/transformers", () => {
    transformers.importedFetch = globalThis.fetch;
    transformers.env.fetch = globalThis.fetch.bind(globalThis);
    return { env: transformers.env, pipeline: transformers.pipeline };
  });
  vi.doMock("onnxruntime-web/ort-wasm-simd-threaded.asyncify.wasm?url", () => ({
    default: "/assets/ort-fixture.wasm",
  }));
  postMessage = vi.fn();
  vi.stubGlobal("self", {
    location: new URL(`${origin}/assets/whisper.worker.js`),
    postMessage,
    addEventListener: (_type: string, listener: typeof handleMessage) => { handleMessage = listener; },
  });
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.doUnmock("@huggingface/transformers");
  vi.doUnmock("onnxruntime-web/ort-wasm-simd-threaded.asyncify.wasm?url");
});

function loadModel() {
  return handleMessage(new MessageEvent("message", {
    data: { type: "load", modelUrl: `${origin}/voice-models/`, modelId: "org/model" },
  }));
}

async function transcribe() {
  await import("./whisper.worker");
  await loadModel();
  // As the page does: the clip is sent only to a worker that has its model.
  if (postMessage.mock.lastCall?.[0].type !== "ready") return;
  await handleMessage(new MessageEvent("message", { data: { type: "clip", id: 1, pcm: new Float32Array(4) } }));
}

it("refuses a weight redirect after a successful main-thread config probe and replies with an error", async () => {
  const network = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    if (String(input) === config) return new Response("{}", { status: 200 });
    // Model the browser's redirect:error refusal, without ever contacting another origin.
    if (init?.redirect === "error") throw new TypeError("redirect to https://foreign.invalid/SECRET");
    return new Response("foreign weights");
  });
  vi.stubGlobal("fetch", network);
  await expect(localSpeechAvailable("/voice-models", "org/model")).resolves.toBe(true);
  transformers.pipeline.mockImplementation(async () => {
    await transformers.env.fetch!(weights);
    return async () => ({ text: "unexpected" });
  });

  await transcribe();

  expect(network).toHaveBeenLastCalledWith(weights, expect.objectContaining({ credentials: "omit", redirect: "error" }));
  expect(postMessage).toHaveBeenLastCalledWith({ type: "load-error", error: "on-device speech unavailable" });
  expect(postMessage.mock.calls.some(([reply]) => reply.type === "done")).toBe(false);
});

it.each(["transformers", "runtime"])("refuses a foreign absolute URL before %s can contact it", async caller => {
  const network = vi.fn(async () => new Response("foreign weights"));
  vi.stubGlobal("fetch", network);
  transformers.pipeline.mockImplementation(async () => {
    const fetchFile = caller === "transformers" ? transformers.env.fetch! : globalThis.fetch;
    await fetchFile("https://foreign.invalid/SECRET");
    return async () => ({ text: "unexpected" });
  });

  await transcribe();

  expect(network).not.toHaveBeenCalled();
  expect(postMessage).toHaveBeenLastCalledWith({ type: "load-error", error: "on-device speech unavailable" });
});

it("loads same-origin model and WASM bytes with credentials omitted and redirects disabled", async () => {
  const network = vi.fn(async () => new Response("local bytes"));
  vi.stubGlobal("fetch", network);
  const bodies: string[] = [];
  transformers.pipeline.mockImplementation(async () => {
    // The library must see the guard even if it captures fetch while the module loads.
    bodies.push(await (await transformers.importedFetch!(config)).text());
    bodies.push(await (await transformers.env.fetch!(weights, { credentials: "include", redirect: "follow" })).text());
    const paths = transformers.env.backends.onnx.wasm.wasmPaths as { wasm: string; mjs?: string };
    expect(new URL(paths.wasm, origin).href).toBe(wasm);
    expect(paths.mjs).toBeUndefined();
    bodies.push(await (await globalThis.fetch(new Request(wasm, { credentials: "include", redirect: "follow" }))).text());
    return async () => ({ text: "local transcript" });
  });

  await transcribe();

  expect(bodies).toEqual(["local bytes", "local bytes", "local bytes"]);
  expect(network).toHaveBeenCalledTimes(3);
  for (const [, init] of network.mock.calls as unknown as [unknown, RequestInit][]) {
    expect(init).toMatchObject({ credentials: "omit", redirect: "error" });
  }
  expect(postMessage).toHaveBeenLastCalledWith({ id: 1, type: "done", text: "local transcript" });
});

it("refuses a cross-origin WASM path override before any runtime request", async () => {
  vi.doMock("onnxruntime-web/ort-wasm-simd-threaded.asyncify.wasm?url", () => ({
    default: "https://foreign.invalid/SECRET.wasm",
  }));
  const network = vi.fn(async () => new Response("foreign runtime"));
  vi.stubGlobal("fetch", network);
  transformers.pipeline.mockResolvedValue(async () => ({ text: "unexpected" }));

  await transcribe();

  expect(network).not.toHaveBeenCalled();
  expect(transformers.pipeline).not.toHaveBeenCalled();
  expect(postMessage).toHaveBeenLastCalledWith({ type: "load-error", error: "on-device speech unavailable" });
});

it.each([
  { url: weights, redirected: true },
  { url: "https://foreign.invalid/SECRET", redirected: false },
])("refuses unsafe response metadata before consuming model bytes (%j)", async metadata => {
  const response = new Response("untrusted weights");
  Object.defineProperties(response, {
    url: { value: metadata.url },
    redirected: { value: metadata.redirected },
  });
  const read = vi.spyOn(response, "arrayBuffer");
  vi.stubGlobal("fetch", vi.fn(async () => response));
  transformers.pipeline.mockImplementation(async () => {
    await (await transformers.env.fetch!(weights)).arrayBuffer();
    return async () => ({ text: "unexpected" });
  });

  await transcribe();

  expect(read).not.toHaveBeenCalled();
  expect(postMessage).toHaveBeenLastCalledWith({ type: "load-error", error: "on-device speech unavailable" });
});

it("reports one figure for the whole download and never goes back to starting before it ends", async () => {
  type Report = (p: { status: string; file?: string; progress?: number }) => void;
  transformers.pipeline.mockImplementation(async (_task: string, _model: string, o: { progress_callback: Report }) => {
    const say = o.progress_callback;
    say({ status: "initiate", file: "config.json" });
    say({ status: "progress_total", progress: 1 });
    say({ status: "progress", file: "config.json", progress: 100 });
    say({ status: "done", file: "config.json" });
    say({ status: "initiate", file: "encoder.onnx" });
    say({ status: "download", file: "encoder.onnx" });
    say({ status: "progress_total", progress: 60 });
    say({ status: "progress", file: "encoder.onnx", progress: 60 });
    say({ status: "progress_total", progress: 100 });
    say({ status: "progress", file: "encoder.onnx", progress: 100 });
    say({ status: "done", file: "encoder.onnx" });
    return async () => ({ text: "" });
  });
  await import("./whisper.worker");
  await loadModel();

  const heard = postMessage.mock.calls.map(([m]) => m).filter((m) => m.type === "progress");
  expect(heard.map((m) => [m.status, m.pct])).toEqual([
    ["loading", undefined], ["downloading", 1], ["downloading", 1], ["downloading", 1],
    ["downloading", 1], ["downloading", 60], ["loading", 100], ["loading", 100],
  ]);
  // All bytes of a file of known size are in: storing it reports nothing, and is no stall.
  expect(heard.map((m) => m.fetching)).toEqual([true, true, false, true, true, true, false, false]);
});

it("a file without a known length counts as on the wire until it is done", async () => {
  type Report = (p: { status: string; file?: string; progress?: number }) => void;
  transformers.pipeline.mockImplementation(async (_task: string, _model: string, o: { progress_callback: Report }) => {
    o.progress_callback({ status: "initiate", file: "encoder.onnx" });
    // With no length the library's total grows with what arrived, so every chunk reads as 100 %.
    o.progress_callback({ status: "progress_total", progress: 100 });
    o.progress_callback({ status: "progress", file: "encoder.onnx", progress: 100 });
    return async () => ({ text: "" });
  });
  await import("./whisper.worker");
  await loadModel();
  expect(postMessage.mock.calls[postMessage.mock.calls.length - 2][0]).toMatchObject({ type: "progress", status: "downloading", fetching: true });
  expect(postMessage).toHaveBeenLastCalledWith({ type: "ready" });
});

it("repeats the load's last word to a page that joins it", async () => {
  let finish = () => {};
  transformers.pipeline.mockImplementation((_task: string, _model: string, o: { progress_callback: (p: unknown) => void }) => {
    o.progress_callback({ status: "initiate", file: "encoder.onnx" });
    return new Promise((done) => { finish = () => done(async () => ({ text: "" })); });
  });
  await import("./whisper.worker");
  const first = loadModel();
  await vi.waitFor(() => expect(postMessage).toHaveBeenCalledTimes(1));
  const second = loadModel();
  expect(postMessage).toHaveBeenCalledTimes(2);
  expect(postMessage.mock.calls[1]).toEqual(postMessage.mock.calls[0]);
  finish();
  await Promise.all([first, second]);
  expect(transformers.pipeline).toHaveBeenCalledTimes(1);
});
