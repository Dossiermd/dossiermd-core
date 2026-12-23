/**
 * Whisper inference worker — the on-device tier of the voice assistant (see `lib/speech.ts`).
 *
 * Runs off the main thread because a WebGPU decode of a 10-second clip is still long enough to
 * jank the confirm dialog. Receives mono 16 kHz Float32 PCM (decoded by the caller, where
 * `OfflineAudioContext` is reliably available) and posts back plain text.
 *
 * **Weights come from OUR origin only.** `env.remoteHost` is pinned to the caller-supplied
 * URL and `allowLocalModels` is off. The Worker also guards every fetch (including ORT's
 * runtime requests): same-origin, no credentials, no redirects. HTTP Workers do not inherit
 * the document's CSP, so the config probe alone cannot contain later weight requests.
 *
 * **So does the runtime.** transformers.js points onnxruntime-web at jsDelivr for its .wasm by
 * default (`wasmPaths` = cdn.jsdelivr.net/npm/onnxruntime-web@…). We overwrite that with the
 * .wasm Vite bundles from our own node_modules (hashed, same-origin) before anything loads. Only
 * `wasm` is set, not `mjs`: onnxruntime-web's WebGPU bundle then uses the JS glue it already
 * embeds (exactly matching that .wasm), and transformers.js skips its fetch-into-a-blob: URL
 * factory cache — so no blob: script is ever imported. The CDN string still exists inside the
 * bundled library; it is overwritten before first use.
 */

import type { AutomaticSpeechRecognitionPipeline } from "@huggingface/transformers";
// The exact build onnxruntime-web's WebGPU bundle expects (its own default is
// `new URL("ort-wasm-simd-threaded.asyncify.wasm", import.meta.url)`).
import ortWasmUrl from "onnxruntime-web/ort-wasm-simd-threaded.asyncify.wasm?url";

function sameOriginUrl(value: string | URL): URL {
  const url = new URL(value, self.location.href);
  if (!/^https?:$/.test(url.protocol) || url.origin !== self.location.origin || url.username || url.password) {
    throw new Error("on-device speech unavailable");
  }
  return url;
}

// Install BEFORE importing transformers.js/ORT: both may capture global fetch during import.
// transformers.js 4.3.1 also exposes env.fetch; ORT's WASM loader calls global fetch directly.
const workerFetch = globalThis.fetch.bind(globalThis);
globalThis.fetch = async (input, init) => {
  try {
    sameOriginUrl(typeof input === "string" || input instanceof URL ? input : input.url);
    const response = await workerFetch(input, { ...init, credentials: "omit", redirect: "error" });
    if (response.redirected) throw new Error();
    if (response.url) sameOriginUrl(response.url);
    return response;
  } catch {
    // Fetch/library errors can embed the rejected URL. Do not expose it to logs or the page.
    throw new Error("on-device speech unavailable");
  }
};

/**
 * fp16 encoder where the GPU can run half-precision shaders (~1.3 GB instead of ~2.5 GB for
 * fp32 — the WebGPU whisper demos' setting), else fp32 so it still runs. The decoder is q4
 * either way, so the whole download is about 1.5 GB on an fp16-capable GPU (the figure the
 * consent banner states).
 */
async function encoderDtype(): Promise<"fp16" | "fp32"> {
  try {
    const gpu = (navigator as unknown as { gpu?: { requestAdapter(): Promise<{ features: Set<string> } | null> } }).gpu;
    const adapter = await gpu?.requestAdapter();
    return adapter?.features.has("shader-f16") ? "fp16" : "fp32";
  } catch {
    return "fp32";
  }
}

/** `load` fetches the model and is answered with `ready`; only then does the page send a clip, so
 *  the audio never waits in here behind a download. */
type Request =
  | { type: "load"; modelUrl: string; modelId: string }
  | { type: "clip"; id: number; pcm: Float32Array };

let asr: Promise<AutomaticSpeechRecognitionPipeline> | null = null;
/** The load's last word, repeated to a page that joins it part-way. */
let lastProgress: Record<string, unknown> | null = null;

function load(modelUrl: string, modelId: string) {
  if (asr) {
    if (lastProgress) self.postMessage(lastProgress);
    return asr;
  }
  // Files whose bytes are still on the wire, and those that have reported a part of a known size.
  const open = new Set<string>();
  const sized = new Set<string>();
  let pct: number | undefined;
  asr = (async () => {
    const modelBase = sameOriginUrl(modelUrl).href;
    const wasmUrl = sameOriginUrl(ortWasmUrl).href;
    const { pipeline, env } = await import("@huggingface/transformers");
    env.fetch = globalThis.fetch;
    // env.backends.onnx shares its wasm object with ORT. Set only wasm, retaining the bundled
    // JS glue and avoiding the library's fetch-into-a-blob factory cache.
    const onnx = env.backends.onnx as { wasm?: { wasmPaths?: unknown } } | undefined;
    if (onnx?.wasm) onnx.wasm.wasmPaths = { wasm: wasmUrl };
    // Pin the weight source before anything can fetch. Trailing slash matters: transformers.js
    // concatenates `remoteHost + remotePathTemplate`.
    env.allowLocalModels = false;
    env.allowRemoteModels = true;
    env.remoteHost = modelBase.endsWith("/") ? modelBase : `${modelBase}/`;
    env.remotePathTemplate = "{model}/";
    const encoder = await encoderDtype();
    return pipeline("automatic-speech-recognition", modelId, {
      dtype: { encoder_model: encoder, decoder_model_merged: "q4" },
      device: "webgpu",
      progress_callback: (p: { status?: string; file?: string; progress?: number }) => {
        if (p.status === "progress_total") {
          // Every file together, so the figure doesn't start again with each one.
          pct = Math.min(100, Math.round(p.progress ?? 0));
          return; // the file's own event follows
        }
        const file = p.file ?? "";
        if (p.status === "progress") {
          if ((p.progress ?? 0) < 100) sized.add(file);
          // Without a length every chunk reads as 100 %, so only "done" ends such a file.
          else if (sized.has(file)) open.delete(file);
        } else if (p.status === "done") open.delete(file);
        else if (p.status !== "ready") open.add(file);
        lastProgress = {
          type: "progress",
          status: pct === undefined || (pct === 100 && open.size === 0) ? "loading" : "downloading",
          pct,
          fetching: open.size > 0,
        };
        self.postMessage(lastProgress);
      },
    }) as Promise<AutomaticSpeechRecognitionPipeline>;
  })();
  return asr;
}

self.addEventListener("message", async (event: MessageEvent<Request>) => {
  const request = event.data;
  if (request.type === "load") {
    try {
      await load(request.modelUrl, request.modelId);
      self.postMessage({ type: "ready" });
    } catch {
      // Reset so a transient failure (e.g. a dropped download) can be retried on the next clip
      // rather than poisoning the worker for the rest of the session.
      asr = null;
      lastProgress = null;
      self.postMessage({ type: "load-error", error: "on-device speech unavailable" });
    }
    return;
  }
  const { id, pcm } = request;
  try {
    const transcriber = await asr!;
    self.postMessage({ id, type: "progress", status: "transcribing" });
    // chunk_length_s handles clips longer than Whisper's 30 s receptive field; quick-log
    // utterances are far shorter, but a rambling one must not be silently truncated.
    const out = await transcriber(pcm, { chunk_length_s: 30, stride_length_s: 5 });
    const text = Array.isArray(out)
      ? out.map((o) => (o as { text?: string }).text ?? "").join(" ")
      : ((out as { text?: string }).text ?? "");
    self.postMessage({ id, type: "done", text });
  } catch {
    // As above: the next clip starts from a fresh model.
    asr = null;
    lastProgress = null;
    self.postMessage({ id, type: "error", error: "on-device speech unavailable" });
  }
});
