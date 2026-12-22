import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import { ApiError, mintEventStreamUrl, LOCAL_PHI_CLEARED_EVENT, sessionIdentity } from "@/lib/api";
import { isRetryableStatus } from "@/lib/readFailure";
import { recoveryFrameDelaySeconds, recoveryRefusalDelaySeconds } from "@/lib/reportAvailability";
import { handleFamilyEvent, resyncAll, setRealtimeStreamLive } from "@/lib/realtime";
import { useAuth } from "@/providers/AuthProvider";

/** The reconnect ladder: the wait doubles per failed attempt, from 1 s up to 30 s. */
const RECONNECT_INITIAL_MS = 1_000;
const RECONNECT_MAX_MS = 30_000;

/** Three server heartbeats (`app/api/events.py` `_HEARTBEAT_SECONDS = 20`, a `ping` event). A
 *  stream silent for this long is dead: a half-open connection raises no error by itself. And only
 *  a stream that stayed up this long proved the server healthy enough to start the ladder again.
 *  Twin of Android `RealtimeClient.STREAM_READ_TIMEOUT_MS` / iOS `RealtimeClient.streamReadTimeout`. */
const STREAM_LIVENESS_MS = 60_000;

/**
 * The wait before reconnect attempt number [failures] (0-based): capped exponential backoff with
 * equal jitter. Never below half the step, so a stream that fails instantly cannot spin; spread
 * across the other half, so every open tab does not reconnect in the same instant after a server
 * restart drops them all at once. Twin of Android `RealtimeClient.reconnectDelayMs` / iOS
 * `RealtimeClient.reconnectDelay` (web keeps its own 1 s first step).
 */
export function reconnectDelayMs(failures: number, random: () => number = Math.random): number {
  const step = Math.min(RECONNECT_INITIAL_MS * 2 ** Math.min(Math.max(failures, 0), 16), RECONNECT_MAX_MS);
  return step / 2 + random() * (step / 2);
}

/** DossierMD refused the ticket in a way asking again cannot change — a server without this
 *  endpoint. A 408/429 means "ask again later", and a 5xx or anything that never reached
 *  DossierMD (a NetworkError) is transient. A rejected session never gets here: the mint returns
 *  null for it. Same rule as the Android/iOS twins. */
function isRefusal(e: unknown): boolean {
  return e instanceof ApiError && !isRetryableStatus(e.status);
}

/**
 * Subscribes to the server's SSE event stream while signed in. Each event says
 * "<resource> changed in <family>", and we invalidate the matching React Query
 * cache (plus every view built from it — lib/realtime.ts REALTIME_FANOUT) so any
 * open view refetches — no polling. A family event goes through
 * lib/realtime.ts `handleFamilyEvent`, which absorbs the echo of this tab's own
 * write (`ownWrite` already refreshed for it); the bridge reports its
 * stream's liveness so an echo is only expected while one can arrive. Renders nothing.
 *
 * The stream heals itself. Each connection needs a freshly minted ticket (it expires 60 s after
 * minting), so the browser's own EventSource retry — which re-sends the same URL — cannot bring a
 * dropped stream back: on error we close it and reconnect ourselves, with a capped, jittered
 * backoff, both after a drop and after a mint that failed. That used to stop for good on the first
 * failed mint (a proxy 502 during a server restart), leaving the app with no live updates until a
 * reload. A stream that falls silent (no event, not even the server's ping, for
 * `STREAM_LIVENESS_MS`) is treated as dropped too. We also reconnect at once when the browser comes
 * back online or the tab becomes visible, and after any gap we resync every view (lib/realtime.ts
 * `resyncAll`, which skips the side-effecting reads) and the account, since the events published
 * meanwhile never arrived. Only a mint that returns null — no session, or DossierMD rejected it —
 * or a refusal stops it, and for good: until the stream's account or families change, nothing asks
 * again.
 *
 * Leaving the page (`pagehide`) suspends it: the stream closes, a waiting reconnect is cancelled
 * and a ticket mint in flight is aborted, so nothing is left to answer a page the browser keeps in
 * its back/forward cache — a response reaching a cached page evicts it, and a reconnect ladder
 * against a refusing server would otherwise never let a page settle before it is left. Only a
 * `pageshow` that restores the page (`persisted`) resumes it, and that reconnect resyncs.
 * Twins: Android `data/RealtimeClient.kt`, iOS `Data/RealtimeClient.swift`.
 */
export function RealtimeBridge() {
  const { user, refreshUser } = useAuth();
  const qc = useQueryClient();
  // Keep the latest refreshUser reachable without re-opening the stream on every render.
  const refreshRef = useRef(refreshUser);
  refreshRef.current = refreshUser;
  // What the stream is subscribed to: the account and its families, both fixed by the server when
  // the stream opens (app/api/events.py). Keyed on this, NOT the user object — AuthProvider sets a
  // new one on every refreshUser (every PATCH /me, and every `profile` event), and re-opening for
  // that tore the stream down and re-minted, losing whatever was published in between. /me lists
  // the families in no fixed order.
  const streamKey = user ? `${user.id}|${user.units.map((u) => u.id).sort().join(",")}` : null;
  // True when events may have been missed: a stream failed, an attempt to open one failed, or a
  // live one was torn down, since the last successful open. A ref rather than effect state
  // because the effect re-runs (and re-opens the stream) when the account or its families
  // change, and that gap loses events too.
  const missedEvents = useRef(false);

  useEffect(() => {
    if (!streamKey) {
      // Signed out: the next sign-in's first open has nothing to catch up on.
      missedEvents.current = false;
      return;
    }
    let es: EventSource | null = null;
    // Unmounted, or DossierMD said no in a way asking again cannot change: nothing may open or
    // schedule again for this stream — not a timer, not the browser coming online, not the tab
    // being shown (the demo account's read-only 403 would otherwise re-POST on every focus).
    let stopped = false;
    // The page was left (pagehide) and has not been restored from the back/forward cache.
    let suspended = false;
    const owner = sessionIdentity();
    const current = () => !stopped && !suspended && owner === sessionIdentity();
    let minting = false;
    // The ticket mint in flight, aborted when the page is left, the session ends or we unmount.
    let mintAbort: AbortController | null = null;
    let retry: number | undefined;
    // Fires when the open stream has been silent for too long.
    let silence: number | undefined;
    // Consecutive failed attempts — the backoff step.
    let failures = 0;
    // The last stream opened but never delivered anything (a proxy that buffers it, say). The next
    // one must deliver before we refetch, or this tab would reload every view on each attempt.
    let mute = false;
    // A server-requested floor: no reconnect before it, not
    // even when the browser comes back online or the tab is shown.
    let notBefore = 0;

    const closeStream = () => {
      setRealtimeStreamLive(false);
      clearTimeout(silence);
      es?.close();
      es = null;
    };

    const catchUp = () => {
      if (!missedEvents.current) return;
      missedEvents.current = false;
      // Events published while no stream was open are gone (pub/sub has no replay), so a
      // missed disconnect or revoke would otherwise stay on screen.
      void resyncAll(qc);
      // The account is not in the query cache (AuthProvider holds /me), so a `profile` event
      // missed meanwhile — a timezone, unit or hidden-page change on another device — needs
      // its own re-fetch, the same one the event runs.
      void refreshRef.current();
    };

    const schedule = (floorSeconds = 0) => {
      if (!current()) return;
      missedEvents.current = true;
      const delay = Math.max(reconnectDelayMs(failures++), floorSeconds * 1000);
      notBefore = floorSeconds > 0 ? Date.now() + floorSeconds * 1000 : 0;
      retry = window.setTimeout(() => {
        retry = undefined;
        notBefore = 0;
        void open();
      }, delay);
    };

    const open = async () => {
      if (!current() || es || minting) return;
      if (retry !== undefined && Date.now() < notBefore) return;
      // An early reconnect (back online, tab shown) replaces the one that was waiting.
      if (retry !== undefined) clearTimeout(retry);
      retry = undefined;
      // Mint a short-lived stream-only ticket (keeps the access token out of the query
      // string / proxy logs), then open the stream with it. The mint refreshes an expired
      // access token itself (a 401 goes through the API layer's single-flight refresh).
      minting = true;
      const abort = new AbortController();
      mintAbort = abort;
      let url: string | null;
      try {
        url = await mintEventStreamUrl(abort.signal);
      } catch (e) {
        // Our own abort (page left, session ended, unmounted): whoever aborted decides what next.
        if (abort.signal.aborted) return;
        // Records being restored (exact 503) or a busy gate (exact 503): the session stays and
        // the normal ladder resumes no sooner than the server's floor. Any other refusal stops
        // for good. Offline, a timeout, the proxy's 502 while the server restarts: try again.
        const floor = e instanceof ApiError ? recoveryRefusalDelaySeconds(e) : null;
        if (floor !== null) schedule(floor);
        else if (isRefusal(e)) stopped = true;
        else schedule();
        return;
      } finally {
        minting = false;
        if (mintAbort === abort) mintAbort = null;
      }
      if (!url) {
        stopped = true; // null: no session, or DossierMD rejected it — stop.
        return;
      }
      if (!current()) return;
      const stream = new EventSource(url);
      es = stream;
      let openedAt: number | undefined;
      let deliveredAt: number | undefined;
      const dropped = () => {
        if (!current() || es !== stream) return;
        closeStream();
        // A server that accepts and hangs up at once must keep backing off, not be re-dialled
        // every second — each reconnect resyncs every open view. Nor does one that opens and then
        // delivers nothing count as healthy, however long it stayed up.
        if (openedAt !== undefined) {
          if (deliveredAt === undefined) mute ||= Date.now() - openedAt >= STREAM_LIVENESS_MS;
          else if (deliveredAt - openedAt >= STREAM_LIVENESS_MS) failures = 0;
        }
        schedule();
      };
      const watchSilence = () => {
        clearTimeout(silence);
        silence = window.setTimeout(dropped, STREAM_LIVENESS_MS);
      };
      const delivered = () => {
        if (!current() || es !== stream) return;
        watchSilence();
        deliveredAt = Date.now();
        mute = false;
        catchUp();
      };
      watchSilence(); // from the start: a connection that never answers is just as dead
      stream.addEventListener("ping", delivered);
      stream.onopen = () => {
        if (!current()) return;
        watchSilence();
        openedAt = Date.now();
        setRealtimeStreamLive(true);
        if (!mute) catchUp();
      };
      stream.onmessage = (e) => {
        if (!current()) return;
        delivered();
        try {
          const ev = JSON.parse(e.data) as { resource?: string; family_id?: string };
          if (ev.resource === "profile") {
            // The signed-in account changed on another device (e.g. measurement units, timezone,
            // temperature unit, country) — refetch /me + re-resolve feature flags live.
            void refreshRef.current();
            qc.invalidateQueries({ queryKey: ["feature-flags"] });
          } else if (ev.resource === "support" && !ev.family_id) {
            // An operator replied / changed a ticket's status (user-scoped) — refetch the
            // ticket list (+ nav badge) and any open thread live.
            qc.invalidateQueries({ queryKey: ["support-tickets"] });
            qc.invalidateQueries({ queryKey: ["support-ticket"] });
          } else if (ev.resource === "devices" && !ev.family_id) {
            // A device was revoked from another session (user-scoped) — probe this session
            // too, so a signed-out idle tab takes the existing session-ended path immediately.
            void refreshRef.current();
            qc.invalidateQueries({ queryKey: ["devices"] });
          } else if (ev.resource && ev.family_id) {
            // The per-resource rules (fan-out, side-effecting prefixes, explanations, flags) live
            // in lib/realtime.ts applyFamilyEvent — shared with this tab's own writes.
            handleFamilyEvent(qc, ev.family_id, ev.resource);
          }
        } catch {
          /* ignore malformed events */
        }
      };
      // The server ends a stream with one fixed `recovery` frame while records are being
      // restored (app/api/events.py). Close it and reconnect only after the floor: no sign-out,
      // no resource refetch, no resync until a stream opens again.
      stream.addEventListener("recovery", (e) => {
        if (!current() || es !== stream) return;
        const floor = recoveryFrameDelaySeconds((e as MessageEvent).data);
        if (floor === null) return;
        closeStream();
        schedule(floor);
      });
      stream.onerror = dropped;
    };

    // The browser says the network is back, or the tab is shown again (background tabs throttle
    // timers): don't sit out the rest of a 30 s wait.
    const reconnectNow = () => void open();
    const onVisible = () => {
      if (document.visibilityState === "visible") reconnectNow();
    };
    window.addEventListener("online", reconnectNow);
    document.addEventListener("visibilitychange", onVisible);

    const stopAtBoundary = () => {
      stopped = true;
      closeStream();
      if (retry !== undefined) clearTimeout(retry);
      mintAbort?.abort();
    };
    window.addEventListener(LOCAL_PHI_CLEARED_EVENT, stopAtBoundary);

    // Leaving the page: leave nothing open, waiting or in flight (see the doc comment above).
    const onPageHide = () => {
      if (suspended) return;
      suspended = true;
      // Whatever is published while the page is away never arrives.
      missedEvents.current = true;
      closeStream();
      if (retry !== undefined) clearTimeout(retry);
      retry = undefined;
      mintAbort?.abort();
    };
    // Restored from the back/forward cache: reconnect, no sooner than a server floor still owed.
    const onPageShow = (e: PageTransitionEvent) => {
      if (!e.persisted || !suspended) return;
      suspended = false;
      const wait = notBefore - Date.now();
      if (wait > 0) {
        retry = window.setTimeout(() => {
          retry = undefined;
          notBefore = 0;
          void open();
        }, wait);
      } else {
        notBefore = 0;
        void open();
      }
    };
    window.addEventListener("pagehide", onPageHide);
    window.addEventListener("pageshow", onPageShow);
    void open();
    return () => {
      window.removeEventListener(LOCAL_PHI_CLEARED_EVENT, stopAtBoundary);
      window.removeEventListener("pagehide", onPageHide);
      window.removeEventListener("pageshow", onPageShow);
      stopped = true;
      mintAbort?.abort();
      // Only a stream that existed leaves a gap (StrictMode's mount/unmount/mount never opens one).
      if (es) missedEvents.current = true;
      closeStream();
      if (retry !== undefined) clearTimeout(retry);
      window.removeEventListener("online", reconnectNow);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [streamKey, qc]);

  return null;
}
