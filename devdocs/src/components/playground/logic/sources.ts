/**
 * Where each widget's logic lives, on every surface. logic.test.ts checks that every path exists,
 * so a moved file fails the docs tests instead of leaving a dead link.
 */
export type TwinSources = {
  web: string[];
  android: string[];
  ios: string[];
  server: string[];
  tests: string[];
};

export const DOSE_SCHEDULE: TwinSources = {
  web: ["web/src/lib/doseSchedule.ts"],
  android: ["android/app/src/main/java/com/dossiermd/ui/DoseSchedule.kt"],
  ios: ["ios/DossierMD/UI/DoseSchedule.swift"],
  server: ["app/services/dose_schedule.py"],
  tests: ["web/src/lib/doseSchedule.test.ts", "tests/test_dose_schedule.py", "android/app/src/test/java/com/dossiermd/TwinLogicTest.kt", "ios/DossierMDTests/TwinLogicTests.swift"],
};

export const LAB_UNITS: TwinSources = {
  web: ["web/src/lib/labs.ts"],
  android: ["android/app/src/main/java/com/dossiermd/ui/LabsScreen.kt"],
  ios: ["ios/DossierMD/Screens/LabsScreen.swift"],
  server: ["app/services/lab_units.py", "app/services/lab.py"],
  tests: ["web/src/lib/labs.test.ts", "tests/test_lab_units.py", "tests/fixtures/lab_reference_ranges_v1.json", "android/app/src/test/java/com/dossiermd/TwinLogicTest.kt"],
};

export const RECURRENCE: TwinSources = {
  web: ["web/src/lib/schedule.ts"],
  android: ["android/app/src/main/java/com/dossiermd/ui/CalendarMonth.kt"],
  ios: ["ios/DossierMD/UI/CalendarMonth.swift"],
  server: ["app/services/schedule.py"],
  tests: ["web/src/lib/schedule.test.ts", "tests/test_calendar_recurrence_vectors.py", "android/app/src/test/java/com/dossiermd/ui/CalendarRecurrenceTest.kt", "ios/DossierMDTests/CalendarRecurrenceTests.swift"],
};

export const BP_VERDICT: TwinSources = {
  web: ["web/src/lib/schedule.ts", "web/src/lib/measurementSummary.ts", "web/src/lib/utils.ts"],
  android: ["android/app/src/main/java/com/dossiermd/ui/Metrics.kt", "android/app/src/main/java/com/dossiermd/ui/PersonScreen.kt"],
  ios: ["ios/DossierMD/UI/Metrics.swift", "ios/DossierMD/UI/MeasurementChart.swift"],
  server: ["app/services/measurement_policy.py"],
  tests: ["web/src/lib/schedule.test.ts", "web/src/lib/parseNumber.test.ts", "android/app/src/test/java/com/dossiermd/TwinLogicTest.kt", "ios/DossierMDTests/TwinLogicTests.swift"],
};

export const ALL_SOURCES = [DOSE_SCHEDULE, LAB_UNITS, RECURRENCE, BP_VERDICT];
