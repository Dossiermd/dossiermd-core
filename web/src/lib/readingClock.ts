import { ApiError, api } from "@/lib/api";
import { effectiveTimeZone, isoDateInZone, zonedIso } from "@/lib/utils";

// TWIN: Android data/offline/ReadingClock.kt ↔ iOS Data/Offline/ReadingClock.swift.

/** This device's clock runs ahead, and the time can't be put right. */
export const CLOCK_AHEAD = "This time is in the future. Check the date and time set on this device.";

/** The server's own refusal of a reading's time, which stored nothing. */
export const refusedAsFuture = (failure: unknown): failure is ApiError =>
  failure instanceof ApiError && failure.status === 422 && failure.isApiResponse && Array.isArray(failure.detail)
  && failure.detail.some((d: { loc?: unknown[] }) => d.loc?.length === 2 && d.loc[0] === "body" && d.loc[1] === "measured_at");

type Create = typeof api.createMeasurement;

/**
 * Sends a log that belongs to a day rather than a moment (water, a self-rated scale:
 * `hydrationMeasuredAt`). Refused as future because this device's clock runs fast, it is sent once
 * more under the same key at the server's own time, as long as that is still on the log's day in the
 * account's time zone. Every Retry sends that same time. TWIN: the phones' `dayTimePutRight`.
 */
export function dayLogSender() {
  const putRight = new Map<string, string>();
  return async (familyId: string, body: Parameters<Create>[1], key: string): ReturnType<Create> => {
    const from = body.measured_at as string, log = `${key} ${from}`;
    const send = () => api.createMeasurement(familyId, { ...body, measured_at: putRight.get(log) ?? from }, { idempotencyKey: key });
    return send().catch((failure) => {
      if (!refusedAsFuture(failure) || !failure.serverTimeMs || putRight.has(log)) throw failure;
      const zone = effectiveTimeZone() || "UTC";
      if (failure.serverTimeMs < Date.parse(zonedIso(isoDateInZone(from, zone)!, "00:00", zone))) throw failure;
      putRight.set(log, new Date(failure.serverTimeMs).toISOString());
      return send();
    });
  };
}
