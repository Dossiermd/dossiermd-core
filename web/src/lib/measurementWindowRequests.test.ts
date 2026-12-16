import {afterEach, describe, expect, it, vi} from "vitest";
import {api} from "./api";
import {setUserTimeZone} from "./utils";

afterEach(() => { setUserTimeZone(undefined); vi.restoreAllMocks(); });
describe("measurement transport windows", () => {
  it("sends the live report account or explicit zone without adding date fields", async () => {
    setUserTimeZone("Asia/Kathmandu");
    const urls: URL[] = [];
    vi.spyOn(globalThis, "fetch").mockImplementation(async input => {
      urls.push(new URL(String(input), "http://localhost"));
      return new Response("{}", {headers: {"content-type": "application/json"}});
    });
    await api.getMemberReport("f1", "m1", {sections: ["measurements"], window_days: 7});
    await api.getMemberReport("f1", "m1", {tz: "Europe/London"});
    expect([...urls[0].searchParams]).toEqual([
      ["sections", "measurements"], ["window_days", "7"], ["tz", "Asia/Kathmandu"],
    ]);
    expect([...urls[1].searchParams]).toEqual([["tz", "Europe/London"]]);
  });

  it("serializes one account-date interval for list, summary, outliers and CSV", async () => {
    setUserTimeZone("Asia/Kathmandu");
    const urls: URL[] = [];
    vi.spyOn(globalThis, "fetch").mockImplementation(async input => {
      const url = new URL(String(input), "http://localhost"); urls.push(url);
      return url.pathname.endsWith(".csv")
        ? new Response("measured_at,value\n", {headers: {"content-disposition": 'attachment; filename="measurements.csv"'}})
        : new Response("[]", {headers: {"content-type": "application/json"}});
    });
    const bounds = {start: "2026-10-16", end: "2026-10-16"};
    await api.listMeasurements("f1", bounds);
    await api.getMeasurementsSummary("f1", bounds);
    await api.getMeasurementOutliers("f1", bounds);
    const csv = await api.exportMeasurementsCsv("f1", bounds);
    expect(csv.filename).toBe("measurements.csv");
    expect(csv.blob.size).toBeGreaterThan(0);
    expect(urls).toHaveLength(4);
    for (const {searchParams: q} of urls) expect([q.get("start"), q.get("end"), q.get("tz")])
      .toEqual(["2026-10-15T18:15:00.000Z", "2026-10-16T18:15:00.000Z", "Asia/Kathmandu"]);
    await api.listMeasurements("f1");
    expect([...urls[4].searchParams]).toEqual([["tz", "Asia/Kathmandu"]]);
    await api.listMeasurements("f1", {limit: 1});
    expect([...urls[5].searchParams]).toEqual([["tz", "Asia/Kathmandu"], ["limit", "1"]]);
  });
});

it("leaves the UTC bucket API date-keyed under a different account zone", async () => {
  setUserTimeZone("Asia/Kathmandu");
  const fetcher = vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response('{"days":[]}', {headers: {"content-type": "application/json"}}));
  await api.getMeasurementsDaily("f1", {start: "2026-10-01", end: "2026-10-16", grain: "day"});
  const q = new URL(String(fetcher.mock.calls[0][0]), "http://localhost").searchParams;
  expect(q.get("start")).toBe("2026-10-01");
  expect(q.get("end")).toBe("2026-10-16");
  expect(q.has("tz")).toBe(false);
});
