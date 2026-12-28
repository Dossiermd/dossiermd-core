import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError, api } from "@/lib/api";
import { dayLogSender } from "@/lib/readingClock";
import { setUserTimeZone } from "@/lib/utils";

// TWIN: Android FastClockReadingTest ↔ iOS FastClockReadingTests, the day log cases.
describe("dayLogSender (water and self-rated scales on a device whose clock runs fast)", () => {
  // The device runs one hour ahead of the server.
  const SERVER_NOW = Date.parse("2026-10-16T12:00:00Z");
  const log = { member_id: "m1", metric_type: "other" as const, custom_metric: "hydration", unit: "ml", value: 250,
    measured_at: "2026-10-16T13:00:00.000Z" };
  const refusal = (loc = ["body", "measured_at"], isApi = true) =>
    Object.assign(new ApiError(422, "refused", [{ loc, msg: "Value error" }], isApi), { serverTimeMs: SERVER_NOW });
  const create = vi.spyOn(api, "createMeasurement");
  const sent = () => create.mock.calls.map(([, body, options]) => [body.measured_at, options?.idempotencyKey]);
  const saved = { id: "r1" } as Awaited<ReturnType<typeof api.createMeasurement>>;

  beforeEach(() => { create.mockReset(); setUserTimeZone("Europe/London"); });
  afterEach(() => setUserTimeZone(null));

  it("sends it once more at the server's time, under the same key", async () => {
    create.mockRejectedValueOnce(refusal()).mockResolvedValueOnce(saved);
    expect(await dayLogSender()("f1", log, "k1")).toBe(saved);
    expect(sent()).toEqual([["2026-10-16T13:00:00.000Z", "k1"], ["2026-10-16T12:00:00.000Z", "k1"]]);
  });

  it("refuses a day that has not begun yet by the server's clock", async () => {
    setUserTimeZone("Pacific/Auckland"); // UTC+13: 12:00Z is 01:00 on the 17th, so the day has begun
    create.mockRejectedValueOnce(refusal()).mockResolvedValueOnce(saved);
    await dayLogSender()("f1", log, "k1");
    expect(create).toHaveBeenCalledTimes(2);

    create.mockReset().mockRejectedValue(refusal());
    setUserTimeZone("Asia/Magadan"); // UTC+11: 23:00 on the 16th by the server, 00:00 on the 17th here
    await expect(dayLogSender()("f1", log, "k2")).rejects.toBeInstanceOf(ApiError);
    expect(create).toHaveBeenCalledTimes(1);
  });

  it("sends the same corrected time again after a lost answer", async () => {
    const send = dayLogSender();
    create.mockRejectedValueOnce(refusal()).mockRejectedValueOnce(new TypeError("lost")).mockResolvedValueOnce(saved);
    await expect(send("f1", log, "k1")).rejects.toThrow("lost");
    await send("f1", log, "k1");
    expect(sent().slice(1)).toEqual([["2026-10-16T12:00:00.000Z", "k1"], ["2026-10-16T12:00:00.000Z", "k1"]]);
  });

  it("changes nothing for another refusal or a page from something in between", async () => {
    for (const failure of [refusal(["body", "value"]), refusal(undefined, false)]) {
      create.mockReset().mockRejectedValue(failure);
      await expect(dayLogSender()("f1", log, "k1")).rejects.toBe(failure);
      expect(create).toHaveBeenCalledTimes(1);
    }
  });
});
