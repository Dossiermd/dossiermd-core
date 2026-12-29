import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api";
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
  const saved = { id: "r1" };
  const create = vi.fn<(body: typeof log) => Promise<typeof saved>>();
  const sent = () => create.mock.calls.map(([body]) => body);

  beforeEach(() => { create.mockReset(); setUserTimeZone("Europe/London"); });
  afterEach(() => setUserTimeZone(null));

  it("sends the same log once more at the server's time", async () => {
    create.mockRejectedValueOnce(refusal()).mockResolvedValueOnce(saved);
    expect(await dayLogSender()(log, "k1", create)).toBe(saved);
    expect(sent()).toEqual([log, { ...log, measured_at: "2026-10-16T12:00:00.000Z" }]);
  });

  it("refuses a day that has not begun yet by the server's clock", async () => {
    setUserTimeZone("Pacific/Auckland"); // UTC+13: 12:00Z is 01:00 on the 17th, so the day has begun
    create.mockRejectedValueOnce(refusal()).mockResolvedValueOnce(saved);
    await dayLogSender()(log, "k1", create);
    expect(create).toHaveBeenCalledTimes(2);

    create.mockReset().mockRejectedValue(refusal());
    setUserTimeZone("Asia/Magadan"); // UTC+11: 23:00 on the 16th by the server, 00:00 on the 17th here
    await expect(dayLogSender()(log, "k2", create)).rejects.toBeInstanceOf(ApiError);
    expect(create).toHaveBeenCalledTimes(1);
  });

  it("sends the same corrected time again after a lost answer", async () => {
    const send = dayLogSender();
    create.mockRejectedValueOnce(refusal()).mockRejectedValueOnce(new TypeError("lost")).mockResolvedValueOnce(saved);
    await expect(send(log, "k1", create)).rejects.toThrow("lost");
    await send(log, "k1", create);
    expect(sent().slice(1).map((body) => body.measured_at)).toEqual(["2026-10-16T12:00:00.000Z", "2026-10-16T12:00:00.000Z"]);
  });

  it("changes nothing for another refusal or a page from something in between", async () => {
    for (const failure of [refusal(["body", "value"]), refusal(undefined, false)]) {
      create.mockReset().mockRejectedValue(failure);
      await expect(dayLogSender()(log, "k1", create)).rejects.toBe(failure);
      expect(create).toHaveBeenCalledTimes(1);
    }
  });
});
