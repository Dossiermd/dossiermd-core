import { describe, expect, it } from "vitest";
import type { TileResult } from "@/lib/hubTypes";
import {
  ANALYSIS_KINDS,
  CORRELATION_CAPTION,
  correlationStrengthLabel,
  DROP_REASON_COPY,
  HubCopy,
  hubBreakpoint,
  hubColumns,
  hubCanBuild, hubEmptyListMessage, tilePresentationState, hubUsesConfiguredHeight,
  isAnalysisKind,
  lagSentence,
  omittedSeriesLine,
  roundHalfAway,
  TILE_KIND_GROUPS,
  TILE_KIND_LABELS,
  tileDescription,
  tileStatusMessage,
} from "./hubs";

const WINDOW = { start: "2026-06-30T00:00:00Z", end: "2026-09-28T00:00:00Z", preset: "90d" };
const ALL = { start: "2019-01-01T00:00:00Z", end: "2026-09-28T00:00:00Z", preset: "all" };
const CUSTOM = { start: "2026-01-01T00:00:00Z", end: "2026-01-31T23:59:59Z", preset: null };

/** A resolved tile. Cast: the generated TileResult lists every data field; tests set only theirs. */
function result(kind: string, extra: Record<string, unknown>): TileResult {
  return { tile_id: "t1", kind, status: "ok", reason: null, detail: null, window: WINDOW, ...extra } as TileResult;
}

describe("hubBreakpoint / hubColumns", () => {
  it("cuts at 1024 and 600 px", () => {
    expect(hubBreakpoint(1024)).toBe("desktop");
    expect(hubBreakpoint(1023)).toBe("tablet");
    expect(hubBreakpoint(600)).toBe("tablet");
    expect(hubBreakpoint(599)).toBe("phone");
  });

  it("matches the index vectors", () => {
    expect(hubColumns("half", "desktop")).toEqual({ columns: 4, span: 2 });
    expect(hubColumns("quarter", "tablet")).toEqual({ columns: 2, span: 1 });
    expect(hubColumns("full", "phone")).toEqual({ columns: 1, span: 1 });
  });

  it("reproduces the whole table", () => {
    expect(hubColumns("quarter", "desktop")).toEqual({ columns: 4, span: 1 });
    expect(hubColumns("full", "desktop")).toEqual({ columns: 4, span: 4 });
    expect(hubColumns("half", "tablet")).toEqual({ columns: 2, span: 1 });
    expect(hubColumns("full", "tablet")).toEqual({ columns: 2, span: 2 });
    expect(hubColumns("quarter", "phone")).toEqual({ columns: 1, span: 1 });
    expect(hubColumns("half", "phone")).toEqual({ columns: 1, span: 1 });
  });

  it("reads a missing width as half", () => {
    expect(hubColumns(undefined, "desktop")).toEqual({ columns: 4, span: 2 });
    expect(hubColumns(null, "tablet")).toEqual({ columns: 2, span: 1 });
  });
});

describe("tileStatusMessage", () => {
  it("matches the index vectors", () => {
    expect(tileStatusMessage("insufficient", "not_enough_days", { have: 9, need: 14 })).toBe(
      "Not enough overlapping days yet — 9 of 14.",
    );
    expect(tileStatusMessage("ok", null, null)).toBeNull();
    expect(tileStatusMessage("forbidden", "journal_private", null)).toBe("This journal is private.");
    expect(tileStatusMessage("insufficient", "not_enough_days", null)).toBe("Not enough data yet.");
  });

  it("covers every row of the copy table", () => {
    expect(tileStatusMessage("client", "anything", null)).toBeNull();
    expect(tileStatusMessage("empty", null, null)).toBe("No data in this window yet.");
    expect(tileStatusMessage("insufficient", "not_enough_readings", { have: 3, need: 5 })).toBe(
      "Not enough readings to compare yet — 3 of 5.",
    );
    expect(tileStatusMessage("insufficient", null, null)).toBe("Not enough data yet.");
    expect(tileStatusMessage("unavailable", "window_too_long", null)).toBe(
      "Only available for windows up to 90 days.",
    );
    expect(tileStatusMessage("unavailable", "too_much_data", null)).toBe(
      "Too much data for this window — choose a shorter one.",
    );
    expect(tileStatusMessage("unavailable", "rollups_incomplete", null)).toBe(
      "Still preparing long-range data — try a shorter window.",
    );
    expect(tileStatusMessage("unavailable", "reference_missing", null)).toBe(
      "Something this tile uses no longer exists.",
    );
    expect(tileStatusMessage("unavailable", "internal_error", null)).toBe("This tile couldn't be loaded.");
    expect(tileStatusMessage("unavailable", null, null)).toBe("This tile couldn't be loaded.");
    expect(tileStatusMessage("forbidden", "private_item", null)).toBe("Hidden because it's marked private.");
    expect(tileStatusMessage("forbidden", null, null)).toBe("You don't have access to this.");
  });

  it("matches the amendment's no_reference_band vector", () => {
    expect(tileStatusMessage("unavailable", "no_reference_band", null)).toBe(
      "No reference range is set for this series.",
    );
  });

  it("treats an unknown status as a failed load, never as fine (T6: the unavailable default)", () => {
    expect(tileStatusMessage("mystery", null, null)).toBe("This tile couldn't be loaded.");
  });
});

describe("omitted series lines", () => {
  it("states each omitted series with the status copy for its reason", () => {
    expect(omittedSeriesLine({ label: "Mood", reason: "journal_private" })).toBe("Mood: This journal is private.");
    expect(omittedSeriesLine({ label: "Birth control", reason: "private_item" })).toBe(
      "Birth control: Hidden because it's marked private.",
    );
    expect(omittedSeriesLine({ label: "HbA1c", reason: "reference_missing" })).toBe(
      "HbA1c: Something this tile uses no longer exists.",
    );
  });
});

describe("correlationStrengthLabel", () => {
  it("matches the index vectors", () => {
    expect(correlationStrengthLabel("moderate", "positive", false)).toBe("Moderate positive link");
    expect(correlationStrengthLabel("strong", "negative", false)).toBe("Strong negative link");
    expect(correlationStrengthLabel("strong", "positive", true)).toBe("No clear link");
    expect(correlationStrengthLabel("none", "none", false)).toBe("No clear link");
  });

  it.each([
    ["weak", "flat"], ["huge", "positive"], ["", "negative"],
    ["moderate", ""], ["strong", "none"], ["toString", "positive"],
  ])("has no clear link for unsupported %s/%s", (strength, direction) => {
    expect(correlationStrengthLabel(strength, direction, false)).toBe("No clear link");
  });

  it("carries the fixed caption", () => {
    expect(CORRELATION_CAPTION).toBe("An association, not a cause.");
  });
});

describe("tile kinds", () => {
  it("groups kinds in the index order", () => {
    expect(TILE_KIND_GROUPS).toEqual([
      {
        label: "At a glance",
        kinds: ["stat", "chart", "adherence", "lab_trend", "sleep", "mood", "appointments", "note"],
      },
      { label: "Analysis", kinds: ["overlay", "correlation", "compare"] },
      {
        label: "Condition panels",
        kinds: [
          "glucose",
          "insulin",
          "carbs",
          "triggers",
          "stand_test",
          "episodes",
          "assessment",
          "documents",
          "screening",
          "medications",
        ],
      },
    ]);
  });

  it("labels every kind exactly", () => {
    expect(TILE_KIND_LABELS).toEqual({
      stat: "Number",
      chart: "Chart",
      adherence: "Adherence",
      lab_trend: "Lab trend",
      sleep: "Sleep",
      mood: "Mood",
      appointments: "Appointments",
      note: "Note",
      overlay: "Overlay chart",
      correlation: "Correlation",
      compare: "Compare periods",
      glucose: "Glucose (time in range)",
      insulin: "Insulin",
      carbs: "Carbs",
      triggers: "Trigger finder",
      stand_test: "Stand test",
      episodes: "Episodes",
      assessment: "Questionnaire scores",
      documents: "Documents",
      screening: "Screening",
      medications: "Medications",
    });
  });

  it("marks the analysis kinds", () => {
    expect([...ANALYSIS_KINDS]).toEqual(["overlay", "correlation", "compare"]);
    expect(isAnalysisKind("correlation")).toBe(true);
    expect(isAnalysisKind("stat")).toBe(false);
  });
});

describe("tileDescription", () => {
  it("matches the index vectors", () => {
    expect(
      tileDescription("stat", "Weight", result("stat", { stat: { stat: "latest", value: 82.0, unit: "kg", n: 1 } })),
    ).toBe("Weight: 82 kg");
    expect(
      tileDescription(
        "stat",
        "Blood pressure",
        result("stat", { stat: { stat: "latest", value: 120, value2: 80, unit: "mmHg", n: 1 } }),
      ),
    ).toBe("Blood pressure: 120/80 mmHg");
    expect(
      tileDescription(
        "correlation",
        "Sleep vs mood",
        result("correlation", {
          correlation: {
            x_label: "Sleep",
            y_label: "Mood",
            points: [],
            n: 38,
            r: 0.4234,
            strength: "moderate",
            direction: "positive",
            likely_chance: false,
            day_basis: "local",
            lag_days: 0,
          },
        }),
      ),
    ).toBe("Sleep vs mood: Moderate positive link, r = 0.42, 38 days.");
  });

  it("prefixes the status copy for any non-ok tile", () => {
    expect(
      tileDescription("correlation", "Sleep vs mood", {
        ...result("correlation", {}),
        status: "insufficient",
        reason: "not_enough_days",
        detail: { have: 9, need: 14 },
      } as TileResult),
    ).toBe("Sleep vs mood: Not enough overlapping days yet — 9 of 14.");
  });

  it("keeps one decimal at most and omits a missing unit", () => {
    expect(
      tileDescription("stat", "Steps", result("stat", { stat: { stat: "mean", value: 8123.456, unit: null, n: 30 } })),
    ).toBe("Steps: 8123.5");
  });

  it("describes compare and chart tiles", () => {
    expect(
      tileDescription(
        "compare",
        "Before and after",
        result("compare", { compare: { stat: "mean", window_a: WINDOW, window_b: WINDOW, rows: [{}, {}] } }),
      ),
    ).toBe("Before and after: 2 series compared.");
    expect(
      tileDescription(
        "overlay",
        "Weight and steps",
        result("overlay", {
          series: {
            series: [
              { label: "Weight", grain: "hour", points: [] },
              { label: "Steps", grain: "day", points: [] },
            ],
            markers: [],
          },
        }),
      ),
    ).toBe("Weight and steps: Weight, Steps, hourly ranges over 90 days.");
  });

  it("matches the amendment's window vectors (preset days, all time)", () => {
    expect(
      tileDescription(
        "chart",
        "Glucose",
        result("chart", { series: { series: [{ label: "Blood glucose", grain: "hour", points: [] }], markers: [] } }),
      ),
    ).toBe("Glucose: Blood glucose, hourly ranges over 90 days.");
    expect(
      tileDescription("overlay", "Sugar & carbs", {
        ...result("overlay", {
          series: {
            series: [
              { label: "Blood glucose", grain: "day", points: [] },
              { label: "Carbs", grain: "day", points: [] },
            ],
            markers: [],
          },
        }),
        window: ALL,
      } as TileResult),
    ).toBe("Sugar & carbs: Blood glucose, Carbs, daily values over all time.");
  });

  it("counts a custom window's inclusive date span", () => {
    expect(
      tileDescription("chart", "Weight", {
        ...result("chart", { series: { series: [{ label: "Weight", grain: "raw", points: [] }], markers: [] } }),
        window: CUSTOM,
      } as TileResult),
    ).toBe("Weight: Weight, readings over 31 days.");
  });

  it.each([
    ["2025-12-31T23:00:00Z", "2026-01-31T22:59:59.999999Z", "Glucose: Blood glucose, daily values over 31 days."],
    ["2026-03-01T05:00:00Z", "2026-04-01T03:59:59.999999Z", "Glucose: Blood glucose, daily values over 31 days."],
    ["2026-01-01T00:00:00Z", "2026-01-01T23:59:59.999999Z", "Glucose: Blood glucose, daily values over 1 days."],
  ])("counts the custom window %s to %s by rounded elapsed days", (start, end, expected) => {
    expect(
      tileDescription("chart", "Glucose", result("chart", {
        window: { start, end, preset: null },
        series: { series: [{ label: "Blood glucose", grain: "day", points: [] }], markers: [] },
      })),
    ).toBe(expected);
  });

  it("rounds half away from zero (T5 amendment)", () => {
    expect(roundHalfAway(-0.425, 2)).toBe(-0.43);
    expect(roundHalfAway(0.425, 2)).toBe(0.43);
    expect(roundHalfAway(82.45, 1)).toBe(82.5);
    expect(
      tileDescription("stat", "Weight", result("stat", { stat: { stat: "latest", value: 82.45, unit: "kg", n: 1 } })),
    ).toBe("Weight: 82.5 kg");
    expect(
      tileDescription(
        "correlation",
        "Steps vs weight",
        result("correlation", {
          correlation: { x_label: "Steps", y_label: "Weight", points: [], n: 20, r: -0.425, strength: "moderate", direction: "negative", likely_chance: false, day_basis: "utc", lag_days: 0 },
        }),
      ),
    ).toBe("Steps vs weight: Moderate negative link, r = -0.43, 20 days.");
  });

  it("falls back to the bare title for a client-rendered tile", () => {
    expect(tileDescription("glucose", "Glucose", { ...result("glucose", {}), status: "client" } as TileResult)).toBe(
      "Glucose",
    );
    expect(tileDescription("note", "Plan", result("note", {}))).toBe("Plan");
  });
});

describe("hub copy", () => {
  it("is exactly the index strings", () => {
    expect(HubCopy).toEqual({
      customize: "Customize",
      done: "Done",
      addTile: "Add tile",
      save: "Save",
      cancel: "Cancel",
      removeTile: "Remove tile",
      moveUp: "Move up",
      moveDown: "Move down",
      size: "Size",
      share: "Share",
      print: "Print",
      newHub: "New hub",
      startFromTemplate: "Start from a template",
      addFirstTile: "Add your first tile",
      hideHub: "Hide this hub",
      showHidden: "Show hidden hubs",
      revertToTemplate: "Revert to template",
      conflictTitle: "Someone else changed this hub",
      loadTheirs: "Load theirs",
      keepMine: "Keep mine",
      leftOutHeading: "Left out of the shared view",
      dropJournal: "Journals are never shared",
      dropPrivateItem: "Marked private",
      blockedShare: "This hub contains information from a private condition and cannot be shared.",
      offline: "Editing needs a connection.",
      ownWindow: "Own window",
      editTile: "Edit tile",
      deleteHub: "Delete hub",
      showThisHub: "Show this hub",
      hubName: "Hub name",
      quarterWidth: "Quarter width",
      halfWidth: "Half width",
      fullWidth: "Full width",
      short: "Short",
      tall: "Tall",
      statLatest: "Latest",
      statAverage: "Average",
      statLowest: "Lowest",
      statHighest: "Highest",
      statCount: "Count",
      statInRange: "In range",
      modePreviousPeriod: "Previous period",
      modeCustom: "Custom periods",
      modeRegimenChange: "Before and after a change",
      before: "Before",
      after: "After",
      lagSameDay: "Same day",
      lagNextDay: "Next day",
      dayBasisLocal: "Days are counted in your time zone.",
      dayBasisUtc: "Days are counted in UTC.",
      lagPairing: "Each day is paired with the next day's {y}.",
      markerEpisodes: "Episodes",
      markerRegimenChanges: "Medication changes",
      markerAnnotations: "Chart notes",
      indexRead: "Dashboards for your recorded conditions, with related readings, results and documents.",
      indexBuild: "Start from a condition template or build your own dashboard.",
      firstHubTitle: "Build your first hub",
      firstHubBody: "Start from a condition template or build your own dashboard.",
      emptyHubTitle: "This hub has no tiles yet",
      emptyBuildBody: "Add available readings, results and panels, or start from a condition template.",
      emptyListRead: "No hubs for {person} yet.",
      emptyListEdit: "No hubs for {person} yet. Add a supported ongoing condition to see its dashboard.",
      emptyListBuild: "No hubs for {person} yet. Start from a condition template or build your own dashboard.",
      allHidden: "All hubs for {person} are hidden.",
      noVisibleTiles: "No tiles are available in this view.",
      moreRead: "Dashboards are available for supported recorded conditions.",
      moreEdit: "Add a supported ongoing condition for {person} to see its dashboard.",
      addCondition: "Add condition for {person}",
      blankHubBody: "Name this dashboard, then add the available tiles you want.",
      templateBody: "The template is a starting layout. You can customize its available tiles.",
      templateDefaultName: "This dashboard will be called “{title}”.",
      noSelectableItems: "No items are available to select.",
      loadingChoices: "Loading available data…",
      choicesReadError: "Couldn't load available data.",
      panelSettings: "This panel uses available recorded data for this person.",
      loadingTemplates: "Loading templates…",
      templatesReadError: "Couldn't load the templates.",
      noTemplates: "No templates are available.",
      loadingTile: "Loading this tile…",
      tileReadError: "Couldn't load this tile",
      noInsulin: "No insulin doses recorded in this period.",
      recordInsulin: "Record insulin",
      noCarbs: "No carbohydrate entries recorded in this period.",
      addFood: "Add food",
      noLabs: "No results recorded in this period.",
      addLabs: "Add lab results",
      noDocuments: "No documents linked to this condition.",
      linkDocument: "Link a document",
      noNumericLabs: "No numeric results are available to chart in this period.",
      documentNeedsCondition: "This dashboard has no linked condition for its documents.",
      viewPerson: "View {person}'s record",
      actionPerson: "{action} for {person}",
      helpBuilder: "When dashboard building is available and you can edit this person's records, you can start from a condition template or customize the available tiles.",
      helpTemplates: "Supported ongoing conditions can provide a dashboard from a template.",
      helpCategory: "View recorded dashboards and, when available, customize their tiles.",
      triggerWindow: "Trigger analysis uses the last 180 days; the selected hub window does not apply.",
      standWindow: "Stand-test summary uses all recorded tests; the selected hub window does not apply.",
      archiveIntro: "Saved dashboards as they were when this archive was made.",
      archiveEmpty: "No saved dashboards in this archive.",
    });
    expect(DROP_REASON_COPY).toEqual({
      journal: "Journals are never shared",
      private_item: "Marked private",
    });
    expect(lagSentence("mood")).toBe("Each day is paired with the next day's mood.");
  });
});


describe("resolved hub capability and presentation", () => {
  it("ties builder promises to resolved capability", () => {
    for (const readiness of ["pending", "error", "resolved"] as const) {
      for (const editable of [false, true]) for (const builder of [false, true]) {
        expect(hubCanBuild(editable, builder, readiness)).toBe(readiness === "resolved" && editable && builder);
      }
    }
    expect(hubEmptyListMessage("Maya Ellison", false, false)).toBe("No hubs for Maya Ellison yet.");
    expect(hubEmptyListMessage("Maya Ellison", true, false)).toBe("No hubs for Maya Ellison yet. Add a supported ongoing condition to see its dashboard.");
    expect(hubEmptyListMessage("Maya Ellison", true, true)).toBe("No hubs for Maya Ellison yet. Start from a condition template or build your own dashboard.");
  });
  it.each([
    [null, true, false, null, "loading"],
    [null, false, true, null, "error"],
    [null, false, false, null, "unavailable"],
    ["forbidden", false, false, false, "unavailable"],
    ["forbidden", false, true, true, "unavailable"],
    ["unavailable", false, false, false, "unavailable"],
    ["insufficient", false, false, false, "unavailable"],
    ["future_status", false, false, false, "unavailable"],
    ["empty", false, false, false, "empty"],
    ["ok", false, false, true, "populated"],
    ["ok", false, false, false, "empty"],
    ["ok", false, false, null, "unavailable"],
    ["client", true, false, null, "loading"],
    ["client", false, true, true, "error"],
    ["client", false, false, false, "empty"],
    ["client", false, false, true, "populated"],
    ["client", false, false, null, "loading"],
    ["empty", true, true, false, "error"],
  ] as const)("maps %s without guessing empty", (status, loading, failed, content, expected) => {
    expect(tilePresentationState(status, loading, failed, content)).toBe(expected);
  });
  it("keeps configured height only for populated tiles and editing", () => {
    for (const state of ["loading", "error", "unavailable", "empty", "populated"] as const) {
      expect(hubUsesConfiguredHeight(state, false)).toBe(state === "populated");
      expect(hubUsesConfiguredHeight(state, true)).toBe(true);
    }
  });
});
