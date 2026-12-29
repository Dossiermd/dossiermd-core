import { newIdempotencyKey } from "@/lib/idempotency";

let origin: string | undefined;

/** This tab's random id: `api.ts` sends it as `X-Event-Origin` on every write and names it when it
 *  opens the event stream, so the server can mark this tab's own echoes (`own: true`,
 *  `app/api/events.py`; 32 hex characters). Made anew on each page load, never stored. */
export function eventOrigin(): string {
  return (origin ??= newIdempotencyKey());
}
