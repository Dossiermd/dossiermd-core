import { useEffect, useRef, useState, useSyncExternalStore } from "react";
import { useQueryClient, type Query } from "@tanstack/react-query";
import { CloudOff } from "lucide-react";
import { api } from "@/lib/api";
import { useOffline } from "@/lib/offlineState";

/** Twins: Android `OfflineState.CANNOT_REACH_SERVER`, iOS `CANNOT_REACH_SERVER` (UI/OfflineState.swift). */
const CANNOT_REACH_SERVER = "Can't reach your DossierMD server";

function onNetworkChange(listener: () => void) {
  window.addEventListener("online", listener);
  window.addEventListener("offline", listener);
  return () => {
    window.removeEventListener("online", listener);
    window.removeEventListener("offline", listener);
  };
}

/** A read with nothing good on screen: never answered, or its last attempt failed. Asking it
 *  again can't make the page worse. A read that HAS its answer is different — a refresh that
 *  fails keeps the data but flips the query to `error`, and a page that checks `isError` before
 *  `data` then swaps what it showed for an error (PersonPage had that shape until the failed-read
 *  repair). */
const hasNoAnswer = (q: Query) => q.state.data === undefined || q.state.status === "error";

/**
 * Slim "not connected" strip across the top of the shell while requests aren't reaching the
 * server. Twin of Android `OfflineBanner` (ui/OfflineState.kt) and iOS `OfflineBanner`.
 *
 * The wording differs from mobile on purpose: those clients serve reads from an encrypted
 * offline vault, so they can say "showing saved data from <t>". Web has no vault by design,
 * so all it can honestly promise is that what's already on screen may be out of date.
 *
 * It also owns recovery: reads that failed during the outage stayed
 * failed after the server came back — the banner cleared, the page still said "couldn't load"
 * until a full reload. So the strip carries a "Try again", and leaving the offline state asks
 * the failed reads again. The browser's own `online` event is TanStack's refetchOnReconnect
 * (lib/queryClient.ts); this is the other signal — the SERVER answering again while the
 * browser never thought it was offline. Reads that kept their data through the outage are
 * refreshed by RealtimeBridge, which invalidates everything when its event stream reopens after
 * a drop: this banner never re-asks them, because it acts before anyone knows the link holds.
 */
export function OfflineBanner() {
  const offline = useOffline();
  // On a network, it is the server that does not answer: it is down, or a VPN it sits behind is off.
  const onNetwork = useSyncExternalStore(onNetworkChange, () => navigator.onLine);
  const queryClient = useQueryClient();
  const wasOffline = useRef(offline);
  // The dataUpdateCount each read had when a recovery last re-sent it. A read that can never
  // finish (a payload bigger than a slow link carries inside the request deadline, an endpoint
  // that 5xxs) raises the banner each time it fails and any unrelated success clears it, so
  // re-sending it on every recovery kept the banner flapping and the link busy for nothing.
  // Once per failure, then: it is asked again after the next success — or when the person asks.
  const resent = useRef(new WeakMap<Query, number>());
  // The server probe in flight, which a second press joins rather than stacking another.
  const probe = useRef<Promise<unknown> | null>(null);
  // The latest press, whose settling ends "Trying…" (an earlier one settling must not).
  const attempt = useRef<Promise<unknown> | null>(null);
  const [trying, setTrying] = useState(false);

  useEffect(() => {
    if (wasOffline.current && !offline) {
      // Only the reads that failed, and only those on screen: a read that already has its
      // answer is not stale because some other request timed out, and an unmounted one
      // refetches on its next mount. cancelRefetch:false joins a read already in flight
      // (typically the very one whose success cleared the banner) instead of re-sending it.
      const failed = queryClient
        .getQueryCache()
        .findAll({
          type: "active",
          predicate: (q) =>
            q.state.status === "error" && resent.current.get(q) !== q.state.dataUpdateCount,
        });
      for (const q of failed) resent.current.set(q, q.state.dataUpdateCount);
      if (failed.length > 0) {
        void queryClient.refetchQueries(
          { predicate: (q) => failed.includes(q) },
          { cancelRefetch: false },
        );
      }
    }
    wasOffline.current = offline;
  }, [offline, queryClient]);

  const tryAgain = () => {
    // Nobody knows yet whether the server can be reached, so this re-asks only the reads with
    // nothing good on screen, plus one small public request that tells us. If that answers,
    // request() marks the app online and the recovery above takes it from there. /instance-info
    // needs no session, carries nothing sensitive and is never cached.
    const settled = () => {
      probe.current = null;
    };
    probe.current ??= api.instanceInfo().then(settled, settled);
    const press = Promise.all([
      probe.current,
      queryClient.refetchQueries(
        { type: "active", predicate: hasNoAnswer },
        { cancelRefetch: false },
      ),
    ]);
    attempt.current = press;
    setTrying(true);
    void press.then(() => {
      if (attempt.current === press) setTrying(false);
    });
  };

  if (!offline) return null;
  return (
    <div
      role="status"
      className="flex items-center gap-2 border-b border-border bg-secondary px-4 py-1.5 text-xs font-medium text-secondary-foreground backdrop-blur"
    >
      <CloudOff className="size-4 shrink-0" aria-hidden="true" />
      <span>
        {onNetwork ? CANNOT_REACH_SERVER : "Not connected"} — anything shown may not be the latest
        data.
      </span>
      {/* Never disabled while the refetch runs: on a slow link a read can take the whole
          request deadline, and the one way out of the banner must not lock itself for that
          long (Android's permanently-disabled "Retrying…"). It does say it is trying,
          so a press is not met with nothing; pressing again joins what is in flight
          (cancelRefetch:false, the shared probe) rather than piling duplicates onto a
          struggling link. Any request that gets through clears the banner via markOnline().
          Inherits the strip's text colour (underlined) rather than the accent, which is not
          guaranteed legible on bg-secondary at this size for every accent/theme. */}
      <button
        type="button"
        aria-busy={trying}
        className="ml-auto shrink-0 font-semibold underline underline-offset-2"
        onClick={tryAgain}
      >
        {trying ? "Trying…" : "Try again"}
      </button>
    </div>
  );
}
