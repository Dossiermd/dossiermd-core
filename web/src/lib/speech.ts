/**
 * On-device speech-to-text for the web voice assistant.
 *
 * **Why this exists.** Android and iOS transcribe on-device only and never call the server.
 * Web was the only client shipping audio anywhere, because the Web Speech API sends it to
 * Google (rejected for that reason). WebGPU changes that: we can run `whisper-large-v3-turbo`
 * in the browser at zero marginal cost, with the audio never leaving the device at all. The
 * download is about 1.5 GB (fp16 encoder where the GPU supports `shader-f16`, q4 decoder), so
 * it is opt-in and offered only once `localSpeechAvailable()` has seen the weights hosted.
 *
 * **Tiering (see `VoiceAssistantDialog`).** on-device → `POST /voice/transcribe` (the
 * in-deployment Whisper sidecar) → type-instead. Every tier already existed except the first,
 * so nothing can regress: if WebGPU is missing, the model is not hosted, or the user declines
 * the download, the dialog behaves exactly as it does today.
 *
 * **Weights are SELF-HOSTED, never fetched from the Hugging Face CDN.** A CDN pull would be
 * third-party egress from a page rendering a patient's health data — the same class of gap
 * the compliance notes already track for Google Fonts. `VITE_WHISPER_MODEL_URL` must point at
 * the page's own origin (the `edge` Caddy). Unset/invalid ⇒ the on-device tier is simply OFF,
 * which is the safe default and what every existing deployment gets until weights are hosted.
 *
 * Twin: Android `ui/VoiceAssistant.kt` (on-device recognizer). The *tiering rule* is the
 * shared contract — only an explicit failure falls back, never a silent downgrade. The ONNX
 * runtime's own .wasm is bundled same-origin too (see `workers/whisper.worker.ts`), so the
 * tier fetches nothing from any CDN.
 */

/** Reject ambiguous configuration before URL parsing can silently repair it. */
export function sameOriginWhisperModelUrl(value: string, origin: string): string {
  if (!value || /[\s\u0000-\u001f\u007f\\?#%]/.test(value) || value.startsWith("//")) return "";
  if (!value.startsWith("/") && !/^https?:\/\/[^/@]+(?:\/|$)/.test(value)) return "";
  if (value.split("/").some(part => part === "." || part === "..")) return "";
  try {
    const url = new URL(value, origin);
    if (!/^https?:$/.test(url.protocol) || url.origin !== origin || url.username || url.password) return "";
    return `${url.href.replace(/\/+$/, "")}/`;
  } catch {
    return "";
  }
}

/** Same-origin base serving the ONNX weights. Empty ⇒ the local tier is disabled. */
export const WHISPER_MODEL_URL: string = sameOriginWhisperModelUrl(
  import.meta.env.VITE_WHISPER_MODEL_URL ?? "",
  typeof window === "undefined" ? "" : window.location.origin,
);

/** Repo-style model id, resolved relative to WHISPER_MODEL_URL. */
export const WHISPER_MODEL_ID: string =
  import.meta.env.VITE_WHISPER_MODEL_ID ?? "onnx-community/whisper-large-v3-turbo";

function safeModelId(value: string): boolean {
  return /^[a-zA-Z0-9_-][a-zA-Z0-9._-]*\/[a-zA-Z0-9_-][a-zA-Z0-9._-]*$/.test(value);
}

/** Whisper's fixed input rate. Anything else must be resampled before inference. */
const TARGET_SAMPLE_RATE = 16_000;

/** How long the worker may go without a word while a model file is on the wire before the
 *  on-device tier is given up for the server one. A download reports progress every chunk, so
 *  this long in silence is a stalled connection, not a slow one. The same 20 s as Android's
 *  `OfflinePolicy.READ_DEADLINE_MS`. */
export const LOCAL_SPEECH_STALL_MS = 20_000;

/** The same, once nothing is being fetched: caching the files, building the WebGPU sessions and
 *  the inference report nothing until they finish, and on a slow device (a clip padded to
 *  Whisper's 30 s window, shaders compiled on the first run) that is well past the stall window —
 *  holding them to it ended a working tier mid-computation, every time. This bound only rescues a
 *  hung GPU. The same 5 min the server tier's transcription gets (`LONG_REQUEST_TIMEOUT_MS` in
 *  lib/api.ts). */
export const LOCAL_SPEECH_COMPUTE_MS = 5 * 60_000;

/** Per-device, per-browser: the weights land in that browser's cache, so this is genuinely
 *  device-local state and belongs in localStorage — NOT in the server-synced `User.onboarding`
 *  map, which would claim consent on devices that never downloaded anything. */
const CONSENT_KEY = "dm.voice.localModelConsent";
//: Values written to CONSENT_KEY. "no" must be stored (not just "absent"), or declining the
//: download is indistinguishable from never having been asked and the prompt returns forever.

export type SpeechProgress = { status: "downloading" | "loading" | "transcribing"; pct?: number };

/** True when this browser could run the model, ignoring consent. */
export function localSpeechSupported(): boolean {
  if (!WHISPER_MODEL_URL || !safeModelId(WHISPER_MODEL_ID)) return false;
  try {
    return typeof navigator !== "undefined" && "gpu" in navigator;
  } catch {
    return false;
  }
}

export function localSpeechConsented(): boolean {
  try {
    return localStorage.getItem(CONSENT_KEY) === "yes";
  } catch {
    // Private mode / blocked storage: treat as "not consented" rather than throwing. The
    // server tier still works, so the feature degrades instead of breaking.
    return false;
  }
}

/** Whether the viewer has answered the prompt at all — yes OR no. Distinct from
 *  `localSpeechConsented`: without this, "Not now" reads identically to "never asked" and the
 *  banner reappears every time the dialog opens. */
export function localSpeechDecided(): boolean {
  try {
    return localStorage.getItem(CONSENT_KEY) !== null;
  } catch {
    return false;
  }
}

export function setLocalSpeechConsent(consented: boolean): void {
  try {
    localStorage.setItem(CONSENT_KEY, consented ? "yes" : "no");
  } catch {
    /* storage unavailable — the choice just won't persist */
  }
}

/** Ready to transcribe on-device right now, with no prompt needed. */
export function localSpeechReady(): boolean {
  return localSpeechSupported() && localSpeechConsented();
}

// One probe per model URL per page load — the answer can't change without a redeploy.
const probes = new Map<string, Promise<boolean>>();

/**
 * Is the model actually HOSTED where `VITE_WHISPER_MODEL_URL` says? A cheap `HEAD` of the
 * model's `config.json` (the bucket layout is `<url>/<model id>/<files>`, matching the worker's
 * `remotePathTemplate`), asked once per session and cached. Any non-OK answer or network error
 * means "not available": a misconfigured or half-mirrored bucket must never show a download
 * prompt that can only fail. Credentials are never sent to the weights origin.
 */
export function localSpeechAvailable(
  base: string = WHISPER_MODEL_URL,
  modelId: string = WHISPER_MODEL_ID,
): Promise<boolean> {
  const validated = sameOriginWhisperModelUrl(base, typeof window === "undefined" ? "" : window.location.origin);
  if (!validated || !safeModelId(modelId)) return Promise.resolve(false);
  const url = `${validated}${modelId}/config.json`;
  let probe = probes.get(url);
  if (!probe) {
    probe = (async () => {
      const controller = new AbortController();
      const timeout = setTimeout(() => controller.abort(), LOCAL_SPEECH_STALL_MS);
      try {
        const res = await fetch(url, { method: "HEAD", credentials: "omit", redirect: "error", signal: controller.signal });
        return res.ok;
      } catch {
        return false;
      } finally {
        clearTimeout(timeout);
      }
    })();
    probes.set(url, probe);
  }
  return probe;
}

/**
 * Decode a recorded clip to the mono 16 kHz Float32 PCM Whisper expects.
 *
 * Deliberately on the MAIN thread: `OfflineAudioContext` is not reliably available in workers,
 * and decoding is milliseconds while inference is seconds — it is the inference that must not
 * block the UI, and that is what the worker is for.
 */
async function decodeToPcm16k(blob: Blob): Promise<Float32Array> {
  const bytes = await blob.arrayBuffer();
  const Ctx: typeof AudioContext =
    window.AudioContext ?? (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext;
  const ctx = new Ctx();
  try {
    const decoded = await ctx.decodeAudioData(bytes);
    // Downmix to mono: Whisper is single-channel and averaging preserves speech better than
    // discarding a channel (a headset may put most of the voice on one side).
    const channels = Array.from({ length: decoded.numberOfChannels }, (_, i) =>
      decoded.getChannelData(i),
    );
    const mono = new Float32Array(decoded.length);
    for (let i = 0; i < decoded.length; i++) {
      let sum = 0;
      for (const ch of channels) sum += ch[i];
      mono[i] = sum / channels.length;
    }
    if (decoded.sampleRate === TARGET_SAMPLE_RATE) return mono;
    const frames = Math.ceil((mono.length * TARGET_SAMPLE_RATE) / decoded.sampleRate);
    const offline = new OfflineAudioContext(1, frames, TARGET_SAMPLE_RATE);
    const buf = offline.createBuffer(1, mono.length, decoded.sampleRate);
    buf.copyToChannel(mono, 0);
    const src = offline.createBufferSource();
    src.buffer = buf;
    src.connect(offline.destination);
    src.start();
    return (await offline.startRendering()).getChannelData(0);
  } finally {
    void ctx.close();
  }
}

let worker: Worker | null = null;
/** Whether `worker` is fetching its model or building the pipeline from it. */
let loading = false;
let seq = 0;
/** How to fail each clip the current worker still owes an answer: `terminate()` fires no event,
 *  so a release mid-transcription would otherwise leave its caller waiting forever. */
const inFlight = new Set<(e: Error) => void>();

type WorkerMessage = {
  /** Only on a clip's own answers; the model's progress is for whoever is listening. */
  id?: number;
  type: "progress" | "ready" | "load-error" | "done" | "error";
  text?: string;
  error?: string;
  status?: SpeechProgress["status"];
  pct?: number;
  fetching?: boolean;
};

/** How long the worker may stay silent after this word (see the two constants above). */
const silenceAfter = (data: WorkerMessage) => (data.fetching ? LOCAL_SPEECH_STALL_MS : LOCAL_SPEECH_COMPUTE_MS);

function getWorker(): Worker {
  if (!worker) {
    const w = new Worker(new URL("../workers/whisper.worker.ts", import.meta.url), {
      type: "module",
    });
    w.addEventListener("message", (event: MessageEvent<WorkerMessage>) => {
      if (worker === w && (event.data.type === "ready" || event.data.type === "load-error")) loading = false;
    });
    worker = w;
  }
  return worker;
}

function stopWorker(): void {
  worker?.terminate();
  worker = null;
  loading = false;
  for (const fail of [...inFlight]) fail(new Error("on-device transcription stopped"));
}

/** Drop the worker (and the several hundred MB of weights it holds) — called when the voice
 *  dialog closes, so an occasional feature doesn't pin that memory for the whole session.
 *
 *  A model still being fetched is the exception: the browser caches only whole files, so stopping
 *  there throws away up to 1.5 GB already received. The waiting clip is dropped (the worker never
 *  had it), the load runs on, and the worker goes as soon as it ends or stalls. */
export function releaseLocalSpeech(): void {
  const w = worker;
  if (!w || !loading) {
    stopWorker();
    return;
  }
  for (const fail of [...inFlight]) fail(new Error("on-device transcription stopped"));
  let stall: ReturnType<typeof setTimeout> | undefined;
  const end = () => {
    clearTimeout(stall);
    w.removeEventListener("message", onMessage);
    w.removeEventListener("error", end);
    // A clip that has joined this load since watches over the worker itself.
    if (worker === w && inFlight.size === 0) stopWorker();
  };
  const onMessage = (event: MessageEvent<WorkerMessage>) => {
    clearTimeout(stall);
    if (event.data.type === "progress") stall = setTimeout(end, silenceAfter(event.data));
    else end();
  };
  w.addEventListener("message", onMessage);
  w.addEventListener("error", end);
  stall = setTimeout(end, LOCAL_SPEECH_STALL_MS);
  // Asks for the load's last word, which says how long a silence is due from here.
  w.postMessage({ type: "load", modelUrl: WHISPER_MODEL_URL, modelId: WHISPER_MODEL_ID });
}

/**
 * Transcribe entirely on-device. Rejects (never silently returns "") so the caller can fall
 * back to the server tier — a silent empty string would look like "I didn't catch that" and
 * strand the user on a tier that isn't working.
 *
 * No regimen hints here: transformers.js' Whisper pipeline has no `prompt_ids` /
 * `initial_prompt` option (v4), so the vocabulary biasing the server tier gets via `hints`
 * would mean hand-building decoder_input_ids — not worth it until the library supports it.
 */
export async function transcribeLocally(
  blob: Blob,
  onProgress?: (p: SpeechProgress) => void,
): Promise<string> {
  if (!localSpeechReady()) throw new Error("on-device speech unavailable");
  const pcm = await decodeToPcm16k(blob);
  const id = ++seq;
  const w = getWorker();
  return new Promise<string>((resolve, reject) => {
    let stall: ReturnType<typeof setTimeout> | undefined;
    const fail = (e: Error) => {
      cleanup();
      reject(e);
    };
    // A worker that dies (top-level throw, OOM, terminate) fires `error` and posts nothing —
    // without this the promise never settles and the dialog is stuck on "Transcribing…"
    // forever, with no way to reach the server tier.
    const onError = (e: ErrorEvent | Event) => {
      fail(new Error((e as ErrorEvent)?.message || "on-device transcription worker failed"));
      if (worker === w) stopWorker();
    };
    // A model download that goes quiet never errors either: the worker caches its pipeline as a
    // promise, so a stalled one held this clip — and every later clip, which joined the same
    // promise — on "Downloading voice model 43%…" for good. Silence for the window the worker's
    // last word calls for ends the worker (and that promise with it, so the next clip starts a
    // fresh download) and rejects, which sends the caller on to the server tier.
    const armStall = (ms: number) => {
      clearTimeout(stall);
      stall = setTimeout(() => {
        fail(new Error("on-device transcription stalled"));
        if (worker === w) stopWorker();
      }, ms);
    };
    const cleanup = () => {
      clearTimeout(stall);
      inFlight.delete(fail);
      w.removeEventListener("message", onMessage);
      w.removeEventListener("error", onError);
    };
    let sent = false;
    const onMessage = (event: MessageEvent<WorkerMessage>) => {
      const data = event.data;
      if (data.id !== undefined ? data.id !== id : sent) return;
      if (data.type === "ready") {
        sent = true;
        armStall(LOCAL_SPEECH_COMPUTE_MS);
        // Transfer the PCM rather than copying it — a minute of audio is ~4 MB.
        w.postMessage({ type: "clip", id, pcm }, [pcm.buffer]);
        return;
      }
      if (data.type === "progress") {
        armStall(silenceAfter(data));
        onProgress?.({ status: data.status ?? "loading", pct: data.pct });
        return;
      }
      cleanup();
      if (data.type === "done") resolve((data.text ?? "").trim());
      else reject(new Error(data.error || "on-device transcription failed"));
    };
    inFlight.add(fail);
    w.addEventListener("message", onMessage);
    w.addEventListener("error", onError);
    // Until the worker's first word it is loading its script and requesting the first file.
    armStall(LOCAL_SPEECH_STALL_MS);
    loading = true;
    w.postMessage({ type: "load", modelUrl: WHISPER_MODEL_URL, modelId: WHISPER_MODEL_ID });
  });
}
