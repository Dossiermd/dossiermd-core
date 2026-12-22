import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { convertLabValue } from "@/lib/labs";
import { formatDate } from "@/lib/utils";
import { SleepTileBody, AdherenceTileBody, AppointmentsTileBody, LabTrendTileBody, MoodTileBody, NoteTileBody } from "./GlanceTileBodies";

afterEach(cleanup);

describe("MoodTileBody (journal text never reaches a hub — only date, mood, tags)", () => {
  it("states the average and what tends to go with brighter days", () => {
    const points = Array.from({ length: 8 }, (_, i) => ({
      entry_date: `2026-09-0${i + 1}`,
      mood: i < 4 ? 5 : 2,
      tags: i < 4 ? ["exercise"] : [],
    }));
    render(<MoodTileBody points={points} />);
    expect(screen.getByText(/Average 3\.5 of 5/)).toBeTruthy();
    expect(screen.getByText(/Brighter days: exercise/)).toBeTruthy();
    expect(screen.getByRole("img", { name: /Mood/ })).toBeTruthy();
    expect(document.body.innerHTML).not.toContain("Date unavailable");
  });

  it("accepts a mood point with no tags", () => {
    render(<MoodTileBody points={[{ entry_date: "2026-09-01", mood: 4 }]} />);
    expect(screen.getByText(/Average 4.0 of 5/)).toBeTruthy();
  });

  it("says so when nothing is rated", () => {
    render(<MoodTileBody points={[{ entry_date: "2026-09-01", mood: null, tags: [] }]} />);
    expect(screen.getByText("No mood ratings in this window.")).toBeTruthy();
  });
});

describe("SleepTileBody chart", () => {
  it("captions the chart with the latest night's date", () => {
    const night = (id: string, night_of: string) =>
      ({ id, member_id: "m", night_of, source: "manual", duration_min: 444, duration_basis: "reported" }) as never;
    const { container } = render(<SleepTileBody entries={[night("a", "2026-09-01"), night("b", "2026-09-02")]} />);
    expect(container.textContent).toContain(`Latest 7h 24m · ${formatDate("2026-09-02")}`);
    expect(container.innerHTML).not.toContain("Date unavailable");
  });
});

describe("AdherenceTileBody", () => {
  it("rings each item with the share of expected doses logged in the window", () => {
    render(
      <AdherenceTileBody
        windowStart="2026-09-01"
        windowEnd="2026-09-10"
        timeZone="UTC"
        asOf={new Date("2026-09-20T12:00:00Z")}
        supplements={[{ id: "s1", name: "Metformin", frequency: "daily", schedule: null, started_on: "2026-09-01", ended_on: null, reminder_times: [] }] as never}
        intakes={["2026-09-01", "2026-09-02", "2026-09-03", "2026-09-04"].map((d, i) => ({ id: `i${i}`, supplement_id: "s1", member_id: "m", taken_on: d })) as never}
      />,
    );
    expect(screen.getByRole("img", { name: "Metformin: 40% of the doses expected over 10 days were logged" })).toBeTruthy();
  });

  it("ends at the item's own day when the doses were read, whatever the reader's clock says", () => {
    // Read at 02:00 UTC on 10 September: still the 9th in New York, whose dose may yet be taken.
    const item = { id: "s1", name: "Metformin", frequency: "daily", started_on: "2026-09-01", ended_on: null, reminder_times: [],
      schedule: { pattern: "daily", every: 1, weekdays: [], month_day: null, cycle_on: null, cycle_off: null, anchor_date: "2026-09-01", slots: [{ time: "20:00", label: null }], remind: false, tz: "America/New_York" } };
    render(
      <AdherenceTileBody
        windowStart="2026-09-01"
        windowEnd="2026-09-10"
        timeZone="UTC"
        asOf={new Date("2026-09-10T02:00:00Z")}
        supplements={[item] as never}
        intakes={Array.from({ length: 8 }, (_, i) => ({ id: `i${i}`, supplement_id: "s1", member_id: "m", taken_on: `2026-09-0${i + 1}` })) as never}
      />,
    );
    expect(screen.getByRole("img", { name: "Metformin: 100% of the doses expected over 9 days were logged" })).toBeTruthy();
  });

  it("never scores an as-needed item", () => {
    render(
      <AdherenceTileBody
        windowStart="2026-09-01"
        windowEnd="2026-09-10"
        timeZone="UTC"
        asOf={new Date("2026-09-20T12:00:00Z")}
        supplements={[{ id: "s2", name: "Inhaler", frequency: "as_needed", schedule: null, started_on: "2026-09-01", ended_on: null, reminder_times: [] }] as never}
        intakes={[]}
      />,
    );
    expect(screen.getByText("No schedule to measure against")).toBeTruthy();
  });
});

describe("AppointmentsTileBody + NoteTileBody", () => {
  it("lists appointments soonest first and leaves reminders out", () => {
    render(
      <AppointmentsTileBody
        events={[
          { id: "e2", title: "Eye screening", event_type: "appointment", scheduled_for: "2026-10-20", scheduled_time: null, status: "scheduled" },
          { id: "e1", title: "Diabetes review", event_type: "appointment", scheduled_for: "2026-10-02", scheduled_time: "09:30", status: "scheduled" },
          { id: "e3", title: "Take metformin", event_type: "supplement", scheduled_for: "2026-10-01", scheduled_time: null, status: "scheduled" },
        ] as never}
      />,
    );
    const titles = screen.getAllByText(/review|screening|metformin/).map((n) => n.textContent);
    expect(titles).toEqual(["Diabetes review", "Eye screening"]);
  });

  it("keeps a note's line breaks", () => {
    render(<NoteTileBody text={"Ask about:\n- HbA1c"} />);
    expect(screen.getByText(/Ask about:/).className).toContain("whitespace-pre-wrap");
  });
});

describe("LabTrendTileBody (A1: dated points in series, resolved flags in lab_results)", () => {
  it("charts the series and names the flagged results in text", () => {
    const WINDOW = { start: "2025-09-28T00:00:00Z", end: "2026-09-28T00:00:00Z", preset: "1y" };
    render(
      <LabTrendTileBody
        memberId="m"
        result={{
          tile_id: "t1",
          kind: "lab_trend",
          status: "ok",
          window: WINDOW,
          series: {
            markers: [],
            band: null,
            series: [
              {
                ref: { domain: "lab", key: "hba1c", field: null },
                label: "HbA1c",
                unit: "%",
                axis: "left",
                grain: "raw",
                cumulative: false,
                total_count: 2,
                excluded: 1,
                fallback_reason: null,
                points: [
                  { t: "2026-03-01T00:00:00Z", v: 6.2 },
                  { t: "2026-09-01T00:00:00Z", v: convertLabValue("hba1c", 62, "mmol/mol", "%")! },
                ],
              },
            ],
          },
          lab_results: [
            { id: "r1", analyte: "hba1c", value: convertLabValue("hba1c", 62, "mmol/mol", "%")!, value_text: null, unit: "%", flag: "high" },
            { id: "r2", analyte: "hba1c", value: 6.2, value_text: null, unit: "%", flag: "normal" },
          ],
        } as never}
      />,
    );
    expect(screen.getByText("7.8 %")).toBeTruthy();
    expect(screen.getByRole("img").getAttribute("aria-label")).toContain("7.8 %");
    expect(screen.getByText("Flag: high")).toBeTruthy();
    expect(screen.queryByText("Flag: normal")).toBeNull();
    expect(screen.getByText("1 result in a unit that couldn't be converted was left out.")).toBeTruthy();
  });
});

it("hub uses the labelled manual fallback and eligible mixed mean",()=>{
 const u={id:"u",member_id:"p",night_of:"2026-07-02",duration_min:480,duration_basis:"unknown",sleep_start:"2026-07-01T23:00:00Z",sleep_end:"2026-07-02T07:00:00Z"};
 const {rerender}=render(<SleepTileBody entries={[u] as never}/>);
 expect(screen.getByText("Time in bed — asleep time not recorded")).toBeTruthy();expect(screen.getByText("8h")).toBeTruthy();
 rerender(<SleepTileBody entries={[u,{...u,id:"r",night_of:"2026-07-03",duration_min:420,duration_basis:"reported"},{...u,id:"d",night_of:"2026-07-04",duration_min:390,duration_basis:"device"}] as never}/>);
 expect(screen.getByText("6h 45m")).toBeTruthy();expect(screen.getByText(/2 eligible asleep nights/)).toBeTruthy();
});
