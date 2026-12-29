import { newIdempotencyKey } from "@/lib/idempotency";

let origin: string | undefined;

/** This tab's random id: `api.ts` sends it as `X-Event-Origin` on every write, and the server puts
 *  it in the live-update events that write causes (`app/realtime.py`, 32 hex characters), so
 *  `lib/realtime.ts` knows its own echo. Made anew on each page load, never stored. */
export function eventOrigin(): string {
  return (origin ??= newIdempotencyKey());
}
