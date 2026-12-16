import { useEffect, useState } from "react";
import { serverRequiresOpaque } from "./api";
import { holdsPasswordNeverSentEvidence } from "./vaultCustody";

let primed: boolean | undefined;
/** Test seam: the mode of the server a suite describes, known before the first render
 *  (`src/test/accountMode.ts`). Production never calls it; every page reads the server. */
export function primeServerPasswordMode(mode: boolean | undefined): void {
  primed = mode;
}

/**
 * Whether this server's logins never send their password (`serverRequiresOpaque`), for a
 * signed-out page that must know BEFORE it offers a password form. `mode` is undefined until the
 * public read answers; `failed` means it could not be read, and the page then offers no form.
 */
export function useServerPasswordMode(enabled = true) {
  const [state, setState] = useState<{ mode: boolean | undefined; failed: boolean }>({ mode: primed, failed: false });
  const [attempt, setAttempt] = useState(0);
  const known = state.mode !== undefined;
  useEffect(() => {
    if (!enabled || known) return;
    let live = true;
    serverRequiresOpaque().then(
      (mode) => { if (live) setState({ mode, failed: false }); },
      () => { if (live) setState({ mode: undefined, failed: true }); },
    );
    return () => { live = false; };
  }, [enabled, known, attempt]);
  return {
    // What this browser already knows outranks the read (and a test's primed answer).
    mode: holdsPasswordNeverSentEvidence() ? true : state.mode,
    failed: state.failed,
    retry: () => { setState({ mode: undefined, failed: false }); setAttempt((n) => n + 1); },
  };
}
