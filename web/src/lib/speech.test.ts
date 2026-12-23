import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { LOCAL_SPEECH_STALL_MS, localSpeechAvailable, sameOriginWhisperModelUrl } from "./speech";

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("sameOriginWhisperModelUrl", () => {
  it.each([
    "", "https://weights.attacker.invalid/", "//weights.attacker.invalid/",
    "data:text/plain,a", "javascript:alert(1)", "http://health.example.org/models",
    "https://user:pass@health.example.org/models", "/models?record=PHI_SENTINEL",
    "/models#PHI_SENTINEL", "https://health.example.org:444/models",
    "https:///health.example.org/models", "https://@health.example.org/models",
    "https://[", "/models\\evil", "/models\n", " /models", "/models%0a",
    "/models%5c", "/models/../other", "/models/%2e%2e/other", "models/relative",
    "/models?", "/models#", "/models\0", "/models\x7f",
  ])("rejects an unavailable or unsafe base %s", value => {
    expect(sameOriginWhisperModelUrl(value, "https://health.example.org")).toBe("");
  });

  it.each(["/voice-models/", "https://health.example.org/voice-models"])("normalizes %s", value => {
    expect(sameOriginWhisperModelUrl(value, "https://health.example.org"))
      .toBe("https://health.example.org/voice-models/");
  });

  it("allows same-origin loopback development HTTP", () => {
    expect(sameOriginWhisperModelUrl("/voice-models", "http://localhost:7401"))
      .toBe("http://localhost:7401/voice-models/");
  });
});

describe("localSpeechAvailable (the hosted-weights probe)", () => {
  it("is false when no model URL is configured, without any request", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    await expect(localSpeechAvailable("", "onnx-community/whisper-large-v3-turbo")).resolves.toBe(false);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("does not probe an injected remote base", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    await expect(localSpeechAvailable("https://weights.attacker.invalid")).resolves.toBe(false);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it.each(["../model", "org/..", "org/model?record=PHI_SENTINEL", "org/model#x",
    "org/a/b", "org/%2e%2e", "org/model\\x", "org/model\n", "org/."])("rejects unsafe model id %s", async model => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    await expect(localSpeechAvailable("/voice-models", model)).resolves.toBe(false);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("refuses redirects to a different weights origin", async () => {
    const fetchMock = vi.fn(async (_url: string, init?: RequestInit) => {
      if (init?.redirect === "error") throw new TypeError("redirect refused");
      return { ok: true };
    });
    vi.stubGlobal("fetch", fetchMock);
    await expect(localSpeechAvailable("/redirect-models", "org/model")).resolves.toBe(false);
    expect(fetchMock).toHaveBeenCalledOnce();
  });

  it("HEADs <url>/<model>/config.json once and caches the answer", async () => {
    const fetchMock = vi.fn(async (_url: string, _init?: RequestInit) => ({ ok: true, status: 200 }));
    vi.stubGlobal("fetch", fetchMock);
    const base = "/voice-models/"; // trailing slash tolerated
    await expect(localSpeechAvailable(base, "org/model-a")).resolves.toBe(true);
    await expect(localSpeechAvailable(base, "org/model-a")).resolves.toBe(true);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(fetchMock).toHaveBeenCalledWith("http://localhost:3000/voice-models/org/model-a/config.json", {
      method: "HEAD",
      credentials: "omit",
      redirect: "error",
      signal: expect.any(AbortSignal),
    });
  });

  it("treats a non-OK answer as not available", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => ({ ok: false, status: 404 })));
    await expect(localSpeechAvailable("/voice-models", "org/missing")).resolves.toBe(false);
  });

  it("treats a network error as not available", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        throw new TypeError("Failed to fetch");
      }),
    );
    await expect(localSpeechAvailable("/down", "org/model-b")).resolves.toBe(false);
  });

  it("bounds a stalled probe so the dialog can offer another tier", async () => {
    vi.useFakeTimers();
    try {
      vi.stubGlobal("fetch", vi.fn((_url: string, init: RequestInit) => new Promise<Response>((_, reject) => {
        init.signal?.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError")));
      })));
      let available: boolean | undefined;
      const probe = localSpeechAvailable("/stalled", "org/model-stalled");
      void probe.then((ok) => { available = ok; });
      await vi.advanceTimersByTimeAsync(LOCAL_SPEECH_STALL_MS);
      expect(available).toBe(false);
      await probe;
    } finally {
      vi.useRealTimers();
    }
  });
});


describe("on-device worker recovery", () => {
// A model download that went quiet held the voice dialog on
// "Downloading voice model 43%…" forever. The worker caches its pipeline as a promise, so the
// stalled one was shared by every later clip, and the server tier — the fallback that works —
// was never reached.
//
// The worker marks each progress message `fetching` while a model file is still on the wire
// (whisper.worker.ts); only those stretches are held to the short stall window.

/** Stands in for the whisper worker: records what it was sent and answers only when told to. */
class FakeWorker extends EventTarget {
  static made: FakeWorker[] = [];
  posted: { type: string; id?: number; pcm?: Float32Array }[] = [];
  terminated = false;
  constructor() {
    super();
    FakeWorker.made.push(this);
  }
  postMessage(msg: { type: string; id?: number }) {
    this.posted.push(msg);
  }
  terminate() {
    this.terminated = true;
  }
  /** Post a worker → page message: about the model until a clip was sent, then about that clip. */
  say(data: Record<string, unknown>) {
    const id = this.posted[this.posted.length - 1].id;
    this.dispatchEvent(new MessageEvent("message", { data: id === undefined ? data : { id, ...data } }));
  }
  /** The model is loaded, so the page sends its clip. */
  ready() {
    this.say({ type: "ready" });
  }
  clips() {
    return this.posted.filter((m) => m.type === "clip");
  }
}

class FakeAudioContext {
  async decodeAudioData() {
    // Already mono 16 kHz, so no resampling path is involved.
    return { numberOfChannels: 1, length: 4, sampleRate: 16_000, getChannelData: () => new Float32Array(4) };
  }
  async close() {}
}

const clip = { arrayBuffer: async () => new ArrayBuffer(8) } as unknown as Blob;

/** speech.ts reads the model URL at import, so each test imports a fresh copy with one set. */
async function loadSpeech(base = "/voice-models/", model = "org/model") {
  vi.resetModules();
  vi.stubEnv("VITE_WHISPER_MODEL_URL", base);
  vi.stubEnv("VITE_WHISPER_MODEL_ID", model);
  return import("./speech");
}

/** Track a promise's outcome without awaiting it, so a test can assert "still pending". */
function track<T>(p: Promise<T>) {
  const s: { state: "pending" | "resolved" | "rejected"; value?: T; error?: unknown } = { state: "pending" };
  p.then(
    (value) => Object.assign(s, { state: "resolved", value }),
    (error) => Object.assign(s, { state: "rejected", error }),
  );
  return s;
}

beforeEach(() => {
  vi.useFakeTimers();
  FakeWorker.made = [];
  vi.stubGlobal("Worker", FakeWorker);
  vi.stubGlobal("AudioContext", FakeAudioContext);
  Object.defineProperty(navigator, "gpu", { value: {}, configurable: true });
  localStorage.setItem("dm.voice.localModelConsent", "yes");
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
  localStorage.clear();
  delete (navigator as { gpu?: unknown }).gpu;
});

it.each([
  ["https://weights.attacker.invalid", "org/model"],
  ["/voice-models/", "org/../model"],
])("invalid configuration never decodes audio or starts a worker", async (base, model) => {
  const speech = await loadSpeech(base, model);
  const arrayBuffer = vi.fn(async () => new ArrayBuffer(8));
  const fetchMock = vi.fn();
  vi.stubGlobal("fetch", fetchMock);
  expect(speech.WHISPER_MODEL_URL).toBe(base.startsWith("https://") ? "" : "http://localhost:3000/voice-models/");
  expect(speech.localSpeechSupported()).toBe(false);
  expect(speech.localSpeechReady()).toBe(false);
  await expect(speech.localSpeechAvailable()).resolves.toBe(false);
  await expect(speech.transcribeLocally({ arrayBuffer } as unknown as Blob))
    .rejects.toThrow("on-device speech unavailable");
  expect(arrayBuffer).not.toHaveBeenCalled();
  expect(fetchMock).not.toHaveBeenCalled();
  expect(FakeWorker.made).toHaveLength(0);
});

describe("transcribeLocally — a stalled on-device tier", () => {
  it("aStalledModelDownloadRejectsSoTheCallerFallsBackToTheServer", async () => {
    const speech = await loadSpeech();
    const result = track(speech.transcribeLocally(clip));
    await vi.advanceTimersByTimeAsync(0);
    const worker = FakeWorker.made[0];
    worker.say({ type: "progress", status: "downloading", pct: 43, fetching: true });

    // Quiet, but not yet for the whole stall window.
    await vi.advanceTimersByTimeAsync(speech.LOCAL_SPEECH_STALL_MS - 1_000);
    expect(result.state).toBe("pending");

    await vi.advanceTimersByTimeAsync(1_000);
    // Rejects — VoiceAssistantDialog's catch then tries POST /voice/transcribe.
    expect(result.state).toBe("rejected");
    // The worker holding the dead download is gone, taking its cached pipeline with it.
    expect(worker.terminated).toBe(true);
  });

  it("theNextClipAfterAStallStartsAFreshWorker", async () => {
    const speech = await loadSpeech();
    track(speech.transcribeLocally(clip));
    await vi.advanceTimersByTimeAsync(0);
    FakeWorker.made[0].say({ type: "progress", status: "downloading", pct: 10, fetching: true });
    await vi.advanceTimersByTimeAsync(speech.LOCAL_SPEECH_STALL_MS);

    const next = track(speech.transcribeLocally(clip));
    await vi.advanceTimersByTimeAsync(0);
    // Reusing the old worker would join its forever-pending pipeline promise.
    expect(FakeWorker.made).toHaveLength(2);
    FakeWorker.made[1].ready();
    FakeWorker.made[1].say({ type: "done", text: " weight is 82 kilos " });
    await vi.advanceTimersByTimeAsync(0);
    expect(next.state).toBe("resolved");
    expect(next.value).toBe("weight is 82 kilos");
  });

  it("aSlowDownloadThatKeepsReportingProgressIsNotCutOff", async () => {
    const speech = await loadSpeech();
    const result = track(speech.transcribeLocally(clip));
    await vi.advanceTimersByTimeAsync(0);
    const worker = FakeWorker.made[0];
    for (let pct = 10; pct <= 100; pct += 10) {
      worker.say({ type: "progress", status: "downloading", pct, fetching: true });
      await vi.advanceTimersByTimeAsync(speech.LOCAL_SPEECH_STALL_MS - 5_000);
    }
    worker.ready();
    worker.say({ type: "progress", status: "transcribing" });
    await vi.advanceTimersByTimeAsync(speech.LOCAL_SPEECH_STALL_MS - 5_000);
    worker.say({ type: "done", text: "slept 7 hours" });
    await vi.advanceTimersByTimeAsync(0);

    expect(result.state).toBe("resolved");
    expect(worker.terminated).toBe(false);
  });

  it("aConnectionThatNeverAnswersIsAStallToo", async () => {
    const speech = await loadSpeech();
    const result = track(speech.transcribeLocally(clip));
    await vi.advanceTimersByTimeAsync(0);
    // transformers.js announces a file (`initiate`) before its request has any bytes to report.
    FakeWorker.made[0].say({ type: "progress", status: "loading", fetching: true });
    await vi.advanceTimersByTimeAsync(speech.LOCAL_SPEECH_STALL_MS);

    expect(result.state).toBe("rejected");
    expect(FakeWorker.made[0].terminated).toBe(true);
  });

  it("theSilentModelStartAfterTheLastFileIsNotCutOff", async () => {
    const speech = await loadSpeech();
    const result = track(speech.transcribeLocally(clip));
    await vi.advanceTimersByTimeAsync(0);
    const worker = FakeWorker.made[0];
    worker.say({ type: "progress", status: "downloading", pct: 100, fetching: true });
    // The last file is in; building the WebGPU sessions posts nothing until the pipeline is ready.
    worker.say({ type: "progress", status: "loading" });
    await vi.advanceTimersByTimeAsync(3 * speech.LOCAL_SPEECH_STALL_MS);
    expect(result.state).toBe("pending");

    worker.ready();
    worker.say({ type: "progress", status: "transcribing" });
    worker.say({ type: "done", text: "pulse 64" });
    await vi.advanceTimersByTimeAsync(0);
    expect(result.state).toBe("resolved");
    expect(worker.terminated).toBe(false);
  });

  it("anInferenceSilentForLongerThanTheStallWindowStillFinishes", async () => {
    const speech = await loadSpeech();
    const result = track(speech.transcribeLocally(clip));
    await vi.advanceTimersByTimeAsync(0);
    const worker = FakeWorker.made[0];
    // Whisper pads every clip to a 30 s window and the first WebGPU run compiles its shaders:
    // on a slow GPU that is well past the stall window, with the worker saying nothing.
    worker.ready();
    worker.say({ type: "progress", status: "transcribing" });
    await vi.advanceTimersByTimeAsync(3 * speech.LOCAL_SPEECH_STALL_MS);
    expect(result.state).toBe("pending");

    worker.say({ type: "done", text: "took my metformin" });
    await vi.advanceTimersByTimeAsync(0);
    expect(result.state).toBe("resolved");
    expect(result.value).toBe("took my metformin");
    expect(worker.terminated).toBe(false);
  });

  it("aHungInferenceStillGivesUpForTheServer", async () => {
    const speech = await loadSpeech();
    const result = track(speech.transcribeLocally(clip));
    await vi.advanceTimersByTimeAsync(0);
    FakeWorker.made[0].ready();
    FakeWorker.made[0].say({ type: "progress", status: "transcribing" });

    await vi.advanceTimersByTimeAsync(speech.LOCAL_SPEECH_COMPUTE_MS - 1_000);
    expect(result.state).toBe("pending");
    await vi.advanceTimersByTimeAsync(1_000);
    expect(result.state).toBe("rejected");
    expect(FakeWorker.made[0].terminated).toBe(true);
  });

  it("releasingTheModelMidTranscriptionSettlesTheCaller", async () => {
    const speech = await loadSpeech();
    const result = track(speech.transcribeLocally(clip));
    await vi.advanceTimersByTimeAsync(0);
    FakeWorker.made[0].ready();

    // Closing the voice dialog releases the worker; `terminate()` itself fires no event.
    speech.releaseLocalSpeech();
    await vi.advanceTimersByTimeAsync(0);

    expect(FakeWorker.made[0].terminated).toBe(true);
    expect(result.state).toBe("rejected");
  });
  const downloading = (pct: number) => ({ type: "progress", status: "downloading", pct, fetching: true });

  it("closingMidDownloadKeepsTheDownloadAndDropsTheClip", async () => {
    const speech = await loadSpeech();
    const result = track(speech.transcribeLocally(clip));
    await vi.advanceTimersByTimeAsync(0);
    const worker = FakeWorker.made[0];
    worker.say(downloading(43));

    speech.releaseLocalSpeech();
    await vi.advanceTimersByTimeAsync(0);
    expect(result.state).toBe("rejected");
    expect(worker.terminated).toBe(false);

    await vi.advanceTimersByTimeAsync(speech.LOCAL_SPEECH_STALL_MS - 1_000);
    worker.say(downloading(80));
    await vi.advanceTimersByTimeAsync(speech.LOCAL_SPEECH_STALL_MS - 1_000);
    expect(worker.terminated).toBe(false);
    // Every file is cached now: the weights are not kept in memory, and nobody's audio was sent.
    worker.ready();
    expect(worker.terminated).toBe(true);
    expect(worker.clips()).toHaveLength(0);
  });

  it("aDownloadThatStallsAfterClosingEndsTheWorker", async () => {
    const speech = await loadSpeech();
    track(speech.transcribeLocally(clip));
    await vi.advanceTimersByTimeAsync(0);
    FakeWorker.made[0].say(downloading(43));
    speech.releaseLocalSpeech();
    await vi.advanceTimersByTimeAsync(speech.LOCAL_SPEECH_STALL_MS);
    expect(FakeWorker.made[0].terminated).toBe(true);
  });

  it("aClipAfterReopeningJoinsTheRunningDownload", async () => {
    const speech = await loadSpeech();
    track(speech.transcribeLocally(clip));
    await vi.advanceTimersByTimeAsync(0);
    const worker = FakeWorker.made[0];
    worker.say(downloading(43));
    speech.releaseLocalSpeech();

    const progress = vi.fn();
    const result = track(speech.transcribeLocally(clip, progress));
    await vi.advanceTimersByTimeAsync(0);
    expect(FakeWorker.made).toHaveLength(1);
    worker.say(downloading(60));
    expect(progress).toHaveBeenLastCalledWith({ status: "downloading", pct: 60 });
    worker.ready();
    expect(worker.terminated).toBe(false);
    expect(worker.clips()).toHaveLength(1);
    worker.say({ type: "done", text: "pulse 64" });
    await vi.advanceTimersByTimeAsync(0);
    expect(result.value).toBe("pulse 64");
  });

  it("aWorkerThatDiesWhileLoadingIsReplacedForTheNextClip", async () => {
    const speech = await loadSpeech();
    const result = track(speech.transcribeLocally(clip));
    await vi.advanceTimersByTimeAsync(0);
    FakeWorker.made[0].dispatchEvent(new Event("error"));
    await vi.advanceTimersByTimeAsync(0);
    expect(result.state).toBe("rejected");
    speech.releaseLocalSpeech();
    track(speech.transcribeLocally(clip));
    await vi.advanceTimersByTimeAsync(0);
    expect(FakeWorker.made).toHaveLength(2);
  });

  it("aFailedLoadLeavesNothingToKeepOnClose", async () => {
    const speech = await loadSpeech();
    const result = track(speech.transcribeLocally(clip));
    await vi.advanceTimersByTimeAsync(0);
    FakeWorker.made[0].say({ type: "load-error", error: "on-device speech unavailable" });
    await vi.advanceTimersByTimeAsync(0);
    expect(result.state).toBe("rejected");
    speech.releaseLocalSpeech();
    expect(FakeWorker.made[0].terminated).toBe(true);
  });

});

});
