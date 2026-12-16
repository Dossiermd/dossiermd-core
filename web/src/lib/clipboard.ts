import { useCallback, useEffect, useRef, useState } from "react";

/** Copy-to-clipboard with a transient "copied" indicator. `copied` holds the most
 *  recently copied text for ~2s so a row can show a tick on the right button. Shared by
 *  every share-link UI so the copy behaviour never diverges.
 *
 *  Truthful by design: `copy` resolves `true` — and sets `copied` — only after the
 *  browser actually wrote the text. A rejection, or no `navigator.clipboard` at all (the
 *  normal case on a self-hoster's plain-http LAN origin), resolves `false` and sets
 *  `failed` instead, so the caller can tell the user to copy the visible value by hand. */
export function useClipboard(resetMs = 2000): {
  copied: string | null;
  failed: string | null;
  copy: (text: string) => Promise<boolean>;
} {
  const [copied, setCopied] = useState<string | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  // The "copied" flip-back. Cleared on unmount: a page that moves on inside `resetMs`
  // (registration continues straight into the app) otherwise left it to fire into an unmounted
  // component — in the test run after jsdom's teardown ("window is not defined").
  const timer = useRef<ReturnType<typeof setTimeout>>(undefined);
  useEffect(() => () => clearTimeout(timer.current), []);
  const copy = useCallback(
    async (text: string) => {
      try {
        await navigator.clipboard.writeText(text);
        setFailed(null);
        setCopied(text);
        clearTimeout(timer.current);
        timer.current = setTimeout(() => setCopied(null), resetMs);
        return true;
      } catch {
        // Blocked, or the API is missing on an insecure origin (navigator.clipboard is
        // undefined, so the call above throws a TypeError). Never claim success.
        setCopied(null);
        setFailed(text);
        return false;
      }
    },
    [resetMs],
  );
  return { copied, failed, copy };
}
