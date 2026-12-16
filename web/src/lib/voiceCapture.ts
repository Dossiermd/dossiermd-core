/**
 * Capture-side logic for the web voice assistant: when to stop recording on its own, and how
 * loud the microphone is. Pure (no DOM, no audio APIs) so the thresholds and the state machine
 * are unit-tested; `VoiceAssistantDialog` feeds it RMS samples from an `AnalyserNode`.
 *
 * The rule, shared with the mobile clients: once SPEECH has been heard, stop after
 * `SILENCE_STOP_MS` of silence (iOS `VoiceAssistant.swift` uses the same 1.6 s), never before a
 * `MIN_CLIP_MS` clip, and always at the `MAX_CLIP_MS` hard cap — a forgotten-open mic or a
 * pocket-dial must not stream forever. Silence BEFORE any speech never stops the take: people
 * pause before they start talking.
 */

/** Silence after speech that ends the take. Same number as iOS; Android's own timer matches. */
export const SILENCE_STOP_MS = 1_600;
/** A shorter clip is never auto-stopped — a cough is not an utterance. */
export const MIN_CLIP_MS = 500;
/** Hard cap on one take, speech or not. */
export const MAX_CLIP_MS = 15_000;
/**
 * RMS (of samples in [-1, 1]) at or above which a frame counts as voice. Two thresholds give
 * hysteresis: a frame between them neither starts speech nor counts as silence once speech is
 * under way, so a soft trailing word doesn't cut the take.
 */
export const SPEECH_RMS = 0.02;
export const SILENCE_RMS = 0.01;
/** Consecutive voiced frames needed to call it speech (a click or a knock is one frame). */
export const SPEECH_MIN_FRAMES = 2;

export type StopReason = "silence" | "max";

export interface GateState {
  startedAt: number;
  /** When speech was first confirmed, or null while we're still waiting for it. */
  speechAt: number | null;
  /** The last frame that sounded like (continuing) voice. */
  lastVoiceAt: number | null;
  /** Consecutive voiced frames — resets on a silent frame. */
  voicedFrames: number;
}

export function initialGate(now: number): GateState {
  return { startedAt: now, speechAt: null, lastVoiceAt: null, voicedFrames: 0 };
}

/** Feed one RMS sample taken at `now` (ms). Returns the next state and whether to stop. */
export function stepGate(
  s: GateState,
  rms: number,
  now: number,
): { state: GateState; stop: StopReason | null } {
  const next: GateState = { ...s };
  if (rms >= SPEECH_RMS) {
    next.voicedFrames = s.voicedFrames + 1;
    next.lastVoiceAt = now;
    if (next.speechAt == null && next.voicedFrames >= SPEECH_MIN_FRAMES) next.speechAt = now;
  } else if (rms < SILENCE_RMS) {
    next.voicedFrames = 0;
  } else if (next.speechAt != null) {
    // Between the thresholds, mid-utterance: still talking, just quietly.
    next.lastVoiceAt = now;
  }
  if (now - s.startedAt >= MAX_CLIP_MS) return { state: next, stop: "max" };
  if (
    next.speechAt != null &&
    next.lastVoiceAt != null &&
    now - next.lastVoiceAt >= SILENCE_STOP_MS &&
    now - s.startedAt >= MIN_CLIP_MS
  ) {
    return { state: next, stop: "silence" };
  }
  return { state: next, stop: null };
}

/** Root-mean-square of a block of samples (0 for an empty block). */
export function rmsOf(samples: ArrayLike<number>): number {
  const n = samples.length;
  if (n === 0) return 0;
  let sum = 0;
  for (let i = 0; i < n; i++) sum += samples[i] * samples[i];
  return Math.sqrt(sum / n);
}

/**
 * RMS → a 0–1 meter level on a decibel scale (-60 dBFS = empty, 0 dBFS = full). A linear
 * scale would sit near zero for ordinary speech and jump only on shouting.
 */
export function meterLevel(rms: number): number {
  if (!(rms > 0)) return 0;
  const db = 20 * Math.log10(rms);
  return Math.min(1, Math.max(0, (db + 60) / 60));
}
