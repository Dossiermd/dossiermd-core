import { useMemo, useRef } from "react";
import { quotaRefusalOf } from "./quotaMessages";
import { isDuplicateRefusal } from "./regimenCreation";
import { outcomeUnknown } from "./writeOutcome";

/**
 * Idempotency keys for creates.
 *
 * A create whose response is lost — a timeout, a dropped connection, a proxy 502 after the server
 * committed — looks exactly like one that never ran, so the user presses Save again. Without a key
 * that second press is a second row: a duplicate reading, dose or person. With the SAME key the
 * server replays the first write instead (`app/services/idempotency.py`).
 *
 * Twin of the mobile clients' per-form `UUID` keys (Android `rememberSaveable { UUID }`, iOS
 * `@State createKey`).
 */

/** A fresh key: 32 hex characters, inside the server's `^[A-Za-z0-9_-]{8,64}$` (an invalid key is
 *  ignored there, and the create silently goes un-keyed). Built from `getRandomValues` rather than
 *  `crypto.randomUUID`, which exists only in a secure context — a self-hoster serving the SPA over
 *  plain http on a LAN would otherwise throw on the first save. */
export function newIdempotencyKey(): string {
  const bytes = new Uint8Array(16);
  crypto.getRandomValues(bytes);
  return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
}

/** One edit attempt: the exact serialized request body (`JSON.stringify` of the body object) and
 *  the `Idempotency-Key` it was sent under. */
export type EditAttempt = { key: string; body: string };

/**
 * The key for an edit whose dialog stays editable after a failure (a regimen edit's PATCH can
 * carry a supply count, which a blind repeat would record twice). A key names ONE exact body:
 * `pending` (the attempt last sent and not yet resolved) is reused only when `body` is identical,
 * else a fresh key is minted. The caller holds the returned pair as its new `pending`, drops it on
 * success or on DossierMD's own refusal (`outcomeUnknown` false), and keeps it when the outcome is
 * unknown, so an unchanged Save replays under the same key.
 *
 * TWIN: Android `ui/FormWriteState.kt` `editAttemptKey` ↔ iOS `UI/WriteSubmit.swift`
 * `editAttemptKey` — the same three vectors pin all three.
 */
export function editAttemptKey(pending: EditAttempt | null, body: string): EditAttempt {
  return pending !== null && pending.body === body ? { key: pending.key, body } : { key: newIdempotencyKey(), body };
}

/**
 * One key per form instance: `get()` mints it at the first submit and returns the same key on
 * every retry; `reset()` discards it where the form's fields are discarded (after a success, a
 * reset, or when the dialog is closed for good). Editing a field does NOT rotate it — a retry
 * with a corrected field is still the same intent. Separate submit paths need separate hooks,
 * and a key must never be reused across endpoints.
 *
 * The handle is stable across renders, so it is safe in dependency arrays.
 */
export function useCreateKey(): { get: () => string; reset: () => void } {
  const key = useRef<string | null>(null);
  return useMemo(
    () => ({
      get: () => (key.current ??= newIdempotencyKey()),
      reset: () => {
        key.current = null;
      },
    }),
    [],
  );
}

/**
 * One key per tap target (e.g. person + row), each kept until THAT target's create lands: the
 * per-row twin of `useCreateKey`, for a list where several rows can each be tapped and retried
 * independently. `get(target)` mints the target's key at its first tap and returns the same key
 * on every retry; `reset(target)` discards only that target's key. Twin of the Android per-row
 * create keys.
 *
 * The handle is stable across renders, so it is safe in dependency arrays.
 */
export function useCreateKeys(): {
  get: (target: string) => string;
  reset: (target: string) => void;
} {
  const keys = useRef(new Map<string, string>());
  return useMemo(
    () => ({
      get: (target: string) => {
        let key = keys.current.get(target);
        if (key === undefined) {
          key = newIdempotencyKey();
          keys.current.set(target, key);
        }
        return key;
      },
      reset: (target: string) => {
        keys.current.delete(target);
      },
    }),
    [],
  );
}

/**
 * Whether a failed create spends its key (mirrors DosesCard.tsx's Log dose).
 *
 * A key is dropped ONLY when DossierMD itself (its own JSON answer) said it has nothing to replay
 * under it: 404 (the replayed resource, or the person, is gone) or 409 (`app/services/idempotency.py` `_receipt`: "idempotency
 * key already used for a different request" — another endpoint or unit — or a domain conflict
 * that wrote nothing). No retry under that key can get past either answer. A proxy's page with one
 * of those statuses says nothing about the write, so it keeps the key and the outcome is unknown.
 * TWIN: Android `FormWriteState.kt` / iOS `WriteSubmit.swift`.
 *
 * Everything else KEEPS it: a NetworkError, 408, 429, 422, 403 and every 5xx. The reservation
 * lives in the resource's own transaction, so a failed request rolls it back (idempotency.py
 * module doc), and many 4xx are answered before the reservation is even made (e.g.
 * app/api/treatment.py `_throttle` runs before `reserve`) — a kept key that wrote nothing is
 * harmless, the next submit simply creates. Dropping it is not: after an earlier unanswered
 * attempt that may have committed, a fresh key on the retry duplicates the create.
 *
 * Structural on purpose (no api.ts import): only `ApiError` carries `status` and `isApiResponse`.
 * An exact quota 409 (person/login limit, family already exists) stored nothing, so it
 * keeps the key like any other definite refusal (`quotaRefusalOf`), and so does a possible
 * duplicate medication: its confirmation goes under the same key (`isDuplicateRefusal`).
 */
export function dropsCreateKey(err: unknown): boolean {
  const { status, isApiResponse } = (err ?? {}) as { status?: unknown; isApiResponse?: unknown };
  return (status === 404 || status === 409) && isApiResponse === true && !quotaRefusalOf(err) && !isDuplicateRefusal(err);
}

/**
 * Whether a failed create may still have saved: no usable answer (`outcomeUnknown`), or a 404/409
 * page that did not come from DossierMD. TWIN: Android `FormWriteState.kt` `gatewayAnswer`.
 */
export function createOutcomeUnknown(err: unknown): boolean {
  const { status, isApiResponse } = (err ?? {}) as { status?: unknown; isApiResponse?: unknown };
  return outcomeUnknown(err) || ((status === 404 || status === 409) && isApiResponse !== true);
}
