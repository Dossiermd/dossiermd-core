import { describe, expect, it } from "vitest";
import {
  CAREGIVER_STATUS_LABEL,
  caregiverAdherenceValue,
  caregiverCanAddPerson,
  caregiverCoverageLine,
  caregiverIsSolo,
  caregiverLastRecorded,
  caregiverPercentCaption,
  caregiverScreens,
  caregiverSoloNote,
  caregiverStatus,
  caregiverUntrackedNote,
  caregiverUntrackedTitle,
  caregiverWindowLabel,
} from "@/lib/caregiver";
import { soloMembers, soloUsers } from "@/lib/solo";
import type { CaregiverMemberRow, UnitUsage } from "@/lib/types";

type Row = Omit<CaregiverMemberRow, "supplements_assessed" | "supplements_unassessed"> &
  Partial<Pick<CaregiverMemberRow, "supplements_assessed" | "supplements_unassessed">>;

// Nothing recorded and nothing flagged — every case below overrides only what it tests.
const row = (over: Partial<Row> = {}): Row => ({
  member_id: "m",
  member_name: "Robin",
  is_self: false,
  upcoming_events: 0,
  supplement_adherence: null,
  critical_labs_recent: 0,
  abnormal_labs_recent: 0,
  overdue_reminders: 0,
  supplements_behind: 0,
  labs_recent: 0,
  appointments_tracked: 0,
  supplements_tracked: 0,
  supplements_assessed: 0,
  supplements_unassessed: 0,
  ...over,
});

describe("caregiverStatus", () => {
  it("puts attention first, over flagged results and anything tracked", () => {
    const tracked = { labs_recent: 4, appointments_tracked: 2, supplements_tracked: 3, abnormal_labs_recent: 2 };
    expect(caregiverStatus(row({ ...tracked, critical_labs_recent: 1 }))).toBe("attention");
    expect(caregiverStatus(row({ ...tracked, overdue_reminders: 1 }))).toBe("attention");
    expect(caregiverStatus(row({ ...tracked, supplements_behind: 1 }))).toBe("attention");
    // A critical result on a person with nothing else on record still needs attention.
    expect(caregiverStatus(row({ critical_labs_recent: 1, abnormal_labs_recent: 1, labs_recent: 1 }))).toBe(
      "attention",
    );
  });

  it("asks for review of abnormal non-critical results — never calls them clear", () => {
    expect(caregiverStatus(row({ abnormal_labs_recent: 2, critical_labs_recent: 0, labs_recent: 3 }))).toBe(
      "review",
    );
    expect(
      caregiverStatus(
        row({ abnormal_labs_recent: 2, labs_recent: 2, appointments_tracked: 5, supplements_tracked: 1 }),
      ),
    ).toBe("review");
  });

  it("is clear only when something is tracked and nothing is flagged", () => {
    expect(caregiverStatus(row({ labs_recent: 3 }))).toBe("clear");
    expect(caregiverStatus(row({ appointments_tracked: 1 }))).toBe("clear");
    expect(caregiverStatus(row({ supplements_tracked: 2, supplements_assessed: 2 }))).toBe("clear");
  });

  it("says untracked when nothing is recorded, rather than implying all is well", () => {
    expect(caregiverStatus(row())).toBe("untracked");
  });
});

describe("CAREGIVER_STATUS_LABEL", () => {
  it("uses the frozen pill copy for every status", () => {
    expect(CAREGIVER_STATUS_LABEL).toEqual({
      attention: "Needs attention",
      review: "Results to review",
      coverage: "Assessment incomplete",
      clear: "No flagged issues",
      untracked: "Not enough logged",
    });
  });
});

// ↔ Android TwinLogicTest.kt ↔ iOS TwinLogicTests.swift; Python pins these literal vectors.
// CAREGIVER_COVERAGE_V1_BEGIN
const CAREGIVER_COVERAGE_V1 = `
[
  ["mixed",7,4,3,2,0,0,0,0,0,"attention","2 of 7 items behind; 3 not yet assessed"],
  ["unknown",7,0,7,0,0,0,0,0,0,"coverage","7 items tracked; none assessed yet"],
  ["clear",7,7,0,0,0,0,0,0,0,"clear","0 of 7 items behind; all assessed"],
  ["none",0,0,0,0,0,0,0,0,0,"untracked","No scheduled regimen to assess"],
  ["one-unknown",1,0,1,0,0,0,0,0,0,"coverage","1 item tracked; none assessed yet"],
  ["one-clear",1,1,0,0,0,0,0,0,0,"clear","0 of 1 item behind; all assessed"],
  ["partial",7,4,3,0,0,0,0,0,0,"coverage","0 of 7 items behind; 3 not yet assessed"],
  ["one-missing",2,1,1,0,0,0,0,0,0,"coverage","0 of 2 items behind; 1 not yet assessed"],
  ["results-first",7,0,7,0,3,0,1,0,0,"review","7 items tracked; none assessed yet"],
  ["critical-first",7,0,7,0,3,0,1,1,0,"attention","7 items tracked; none assessed yet"],
  ["overdue-first",7,0,7,0,0,1,0,0,1,"attention","7 items tracked; none assessed yet"],
  ["lab-only",0,0,0,0,3,0,0,0,0,"clear","No scheduled regimen to assess"],
  ["appointment-only",0,0,0,0,0,1,0,0,0,"clear","No scheduled regimen to assess"],
  ["legacy",7,null,null,0,0,0,0,0,0,"coverage","7 items tracked; assessment coverage unavailable"]
]
`;
// CAREGIVER_COVERAGE_V1_END

type CoverageVector = [string, number, number | null, number | null, number, number, number, number, number, number, string, string];
const vectors: CoverageVector[] = JSON.parse(CAREGIVER_COVERAGE_V1);

describe("caregiver coverage twins", () => {
  it.each(vectors)("%s status and coverage", (_id, tracked, assessed, unassessed, behind, labs, appointments, abnormal, critical, overdue, status, line) => {
    const m = row({
      supplements_tracked: tracked,
      supplements_assessed: assessed ?? undefined,
      supplements_unassessed: unassessed ?? undefined,
      supplements_behind: behind,
      labs_recent: labs,
      appointments_tracked: appointments,
      abnormal_labs_recent: abnormal,
      critical_labs_recent: critical,
      overdue_reminders: overdue,
    });
    expect(caregiverStatus(m)).toBe(status);
    expect(caregiverCoverageLine(m)).toBe(line);
  });

  it.each([
    [undefined, undefined], [undefined, 0], [7, undefined],
  ])("keeps legacy coverage unknown with a percentage (%s, %s)", (assessed, unassessed) => {
    const m = row({
      supplements_tracked: 7,
      supplements_assessed: assessed,
      supplements_unassessed: unassessed,
      supplement_adherence: 0.9,
    });
    expect(caregiverStatus(m)).toBe("coverage");
    expect(caregiverCoverageLine(m)).toBe("7 items tracked; assessment coverage unavailable");
    expect(caregiverAdherenceValue(m.supplement_adherence)).toBe("90%");
    expect(caregiverPercentCaption).toBe("Lowest assessed item");
  });

  it("uses the server window with singular days", () => {
    expect(caregiverWindowLabel(14)).toBe("Over the last 14 days");
    expect(caregiverWindowLabel(21)).toBe("Over the last 21 days");
    expect(caregiverWindowLabel(1)).toBe("Over the last 1 day");
  });

  it("rounds a server minimum half up and keeps unknown distinct from zero", () => {
    expect(caregiverAdherenceValue(0.505)).toBe("51%");
    expect(caregiverAdherenceValue(0)).toBe("0%");
    expect(caregiverAdherenceValue(1)).toBe("100%");
    expect(caregiverAdherenceValue(null)).toBe("—");
    expect(caregiverAdherenceValue(undefined)).toBe("—");
  });
});

// ↔ Android CaregiverScreenTest.kt ↔ iOS CaregiverScreenTests.swift.
describe("caregiver overview copy", () => {
  it("is the same on every client", () => {
    expect(caregiverUntrackedTitle).toBe("No tracking data yet");
    expect(caregiverUntrackedNote).toBe("No appointments, recent lab results or scheduled regimen on record yet.");
    expect(caregiverSoloNote).toBe("Caregiver overview brings together the people you help care for.");
    expect(caregiverLastRecorded("3 May", "1 Apr")).toBe("Last lab result 3 May · Last appointment 1 Apr");
    expect(caregiverLastRecorded("3 May", null)).toBe("Last lab result 3 May");
    expect(caregiverLastRecorded(null, "1 Apr")).toBe("Last appointment 1 Apr");
    expect(caregiverLastRecorded(null, null)).toBeNull();
  });

  it("is solo only when nobody else is in the overview", () => {
    expect(caregiverIsSolo([])).toBe(true);
    expect(caregiverIsSolo([{ is_self: true }])).toBe(true);
    expect(caregiverIsSolo([{ is_self: true }, { is_self: false }])).toBe(false);
  });
});

const usage = (member_seats: number | null, members_used: number): UnitUsage => ({
  member_seats, members_used, user_seats: 1, users_used: 1,
  storage_used_bytes: 0, storage_quota_bytes: null, upload_limits: { file_bytes: 26214400, total_bytes: 104857600, files: 200 },
  preferred_taxonomy: "none", nutrition_units: "metric",
  default_private: false, hide_past_reminders: true,
  caregiver_digest_enabled: false, digest_email_enabled: false,
  archive_import_enabled: false, billing_enabled: false, cancel_at_period_end: false,
});

describe("caregiver add-person capacity", () => {
  it.each<[string, UnitUsage | undefined, boolean]>([
    ["absent usage", undefined, false],
    ["solo full", usage(1, 1), false],
    ["space", usage(5, 1), true],
    ["full", usage(5, 5), false],
    ["unlimited", usage(null, 1), true],
    ["downgraded", usage(1, 2), false],
  ])("%s respects capacity and write permission", (_id, u, expected) => {
    expect(caregiverCanAddPerson(u, true)).toBe(expected);
    expect(caregiverCanAddPerson(u, false)).toBe(false);
  });

  it("preserves the seat-aware solo predicates independently of create capacity", () => {
    expect(soloMembers(undefined)).toBe(false);
    expect(soloUsers(undefined)).toBe(false);
    expect(soloMembers(usage(1, 1))).toBe(true);
    expect(soloMembers(usage(1, 2))).toBe(false);
    expect(soloUsers(usage(1, 1))).toBe(true);
    expect(soloUsers({ ...usage(1, 2), users_used: 2 })).toBe(false);
  });

  it("lists only the catalog's cognition, function and falls screens, in catalog order", () => {
    const catalog = [
      { key: "phq9", short_name: "PHQ-9", category: "mental_health" },
      { key: "screen_b", short_name: "Screen B", category: "falls" },
      { key: "screen_a", short_name: "Screen A", category: "function" },
      { key: "screen_c", short_name: "Screen C", category: "cognition" },
    ];
    expect(caregiverScreens(catalog)).toEqual([
      { key: "screen_b", label: "Screen B" },
      { key: "screen_a", label: "Screen A" },
      { key: "screen_c", label: "Screen C" },
    ]);
    expect(caregiverScreens([])).toEqual([]);
  });
});
