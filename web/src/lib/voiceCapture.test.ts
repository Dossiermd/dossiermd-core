import { describe, expect, it } from "vitest";
import {
  MAX_CLIP_MS,
  MIN_CLIP_MS,
  SILENCE_RMS,
  SILENCE_STOP_MS,
  SPEECH_RMS,
  initialGate,
  meterLevel,
  rmsOf,
  stepGate,
  type GateState,
  type StopReason,
} from "./voiceCapture";

const LOUD = SPEECH_RMS * 5;
const QUIET = SILENCE_RMS / 4;
const SOFT = (SPEECH_RMS + SILENCE_RMS) / 2; // between the thresholds

/** Feed `rms` every `stepMs` from `from` to `to` (inclusive); stop at the first stop signal. */
function run(
  s: GateState,
  rms: number,
  from: number,
  to: number,
  stepMs = 50,
): { state: GateState; stop: StopReason | null; at: number } {
  let state = s;
  for (let t = from; t <= to; t += stepMs) {
    const r = stepGate(state, rms, t);
    state = r.state;
    if (r.stop) return { state, stop: r.stop, at: t };
  }
  return { state, stop: null, at: to };
}

describe("silence gate", () => {
  it("uses the iOS silence window", () => {
    expect(SILENCE_STOP_MS).toBe(1600);
    expect(MAX_CLIP_MS).toBe(15_000);
  });

  it("never stops on silence before any speech — only at the hard cap", () => {
    const r = run(initialGate(0), QUIET, 0, 20_000);
    expect(r.stop).toBe("max");
    expect(r.at).toBe(MAX_CLIP_MS);
  });

  it("stops ~1.6 s after speech ends", () => {
    let r = run(initialGate(0), LOUD, 0, 2000);
    expect(r.stop).toBeNull();
    expect(r.state.speechAt).not.toBeNull();
    r = run(r.state, QUIET, 2050, 10_000);
    expect(r.stop).toBe("silence");
    // last voiced frame at 2000 → stop at the first frame ≥ 1600 ms later
    expect(r.at).toBe(2000 + SILENCE_STOP_MS);
  });

  it("a single loud frame (a click) is not speech", () => {
    let s = stepGate(initialGate(0), LOUD, 0).state;
    s = run(s, QUIET, 50, 5000).state;
    expect(s.speechAt).toBeNull();
  });

  it("a soft trailing word keeps the take open", () => {
    let r = run(initialGate(0), LOUD, 0, 1000);
    r = run(r.state, SOFT, 1050, 2500); // quiet but not silent — still talking
    expect(r.stop).toBeNull();
    r = run(r.state, QUIET, 2550, 10_000);
    expect(r.stop).toBe("silence");
    expect(r.at).toBe(2500 + SILENCE_STOP_MS);
  });

  it("a pause shorter than the window does not stop it", () => {
    let r = run(initialGate(0), LOUD, 0, 1000);
    r = run(r.state, QUIET, 1050, 2500); // 1.5 s pause
    expect(r.stop).toBeNull();
    r = run(r.state, LOUD, 2550, 3500);
    expect(r.stop).toBeNull();
  });

  it("never auto-stops a clip shorter than the minimum", () => {
    // Speech confirmed at t=50, then silence — but with a shrunken window the clip-length floor
    // is what holds: simulate by checking the state at MIN_CLIP_MS - 1.
    const s: GateState = { startedAt: 0, speechAt: 0, lastVoiceAt: -SILENCE_STOP_MS, voicedFrames: 0 };
    expect(stepGate(s, QUIET, MIN_CLIP_MS - 1).stop).toBeNull();
    expect(stepGate(s, QUIET, MIN_CLIP_MS).stop).toBe("silence");
  });

  it("the hard cap wins even mid-speech", () => {
    const r = run(initialGate(0), LOUD, 0, 30_000);
    expect(r.stop).toBe("max");
    expect(r.at).toBe(MAX_CLIP_MS);
  });
});

describe("rmsOf / meterLevel", () => {
  it("computes RMS", () => {
    expect(rmsOf([])).toBe(0);
    expect(rmsOf([0.5, -0.5, 0.5, -0.5])).toBeCloseTo(0.5);
  });

  it("maps RMS onto a 0–1 dB scale", () => {
    expect(meterLevel(0)).toBe(0);
    expect(meterLevel(Number.NaN)).toBe(0);
    expect(meterLevel(1)).toBe(1);
    expect(meterLevel(0.001)).toBeCloseTo(0); // -60 dBFS
    expect(meterLevel(0.0316)).toBeCloseTo(0.5, 1); // ~-30 dBFS
    expect(meterLevel(4)).toBe(1);
  });
});
