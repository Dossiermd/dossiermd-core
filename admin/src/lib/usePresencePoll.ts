import { useEffect, useRef, useState } from "react";

// A poll that meets an expired access token refreshes the operator session, and a refresh
// renews the 30-minute idle deadline. So every console poll runs only while a person is there:
// the tab is visible and there was input within this limit (one access token's life). That
// makes it the most any poll can add to the idle limit — an unattended console signs out about
// 35 minutes after its last input, never at the 8-hour absolute end.
export const QUIET_LIMIT_MS = 5 * 60_000;
const INPUT_EVENTS = ["pointerdown", "pointermove", "keydown", "wheel"];

interface PresencePollOptions {
  /** False stops the poll entirely (e.g. a feature switched off). Default true. */
  enabled?: boolean;
  /** Treat the tab becoming visible again as presence and catch up at once. Default false. */
  resumeOnVisible?: boolean;
}

/** Run `poll` every `intervalMs` while the tab is visible and someone used the console within
 *  QUIET_LIMIT_MS. A skipped tick pauses the poll (`paused` is true); the next input resumes
 *  it with an immediate `poll`. */
export function usePresencePoll(
  poll: () => void,
  intervalMs: number,
  { enabled = true, resumeOnVisible = false }: PresencePollOptions = {},
): { paused: boolean } {
  const [paused, setPaused] = useState(false);
  const pollRef = useRef(poll);
  pollRef.current = poll;
  const pausedRef = useRef(false);
  const lastInput = useRef(Date.now());

  useEffect(() => {
    if (!enabled) return;
    const run = () => {
      pausedRef.current = false;
      setPaused(false);
      pollRef.current();
    };
    const present = () => {
      lastInput.current = Date.now();
      if (pausedRef.current) run();
    };
    const onVisible = () => {
      if (!document.hidden) {
        lastInput.current = Date.now();
        run();
      }
    };
    const timer = setInterval(() => {
      if (document.hidden || Date.now() - lastInput.current >= QUIET_LIMIT_MS) {
        pausedRef.current = true;
        setPaused(true);
      } else run();
    }, intervalMs);
    // Capture, so a dialog that stops propagation still counts as use.
    for (const name of INPUT_EVENTS) window.addEventListener(name, present, { capture: true, passive: true });
    if (resumeOnVisible) document.addEventListener("visibilitychange", onVisible);
    return () => {
      clearInterval(timer);
      for (const name of INPUT_EVENTS) window.removeEventListener(name, present, { capture: true });
      if (resumeOnVisible) document.removeEventListener("visibilitychange", onVisible);
    };
  }, [enabled, intervalMs, resumeOnVisible]);

  return { paused };
}
