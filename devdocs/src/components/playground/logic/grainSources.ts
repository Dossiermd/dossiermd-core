/**
 * Where the chart-grain rules live, on every surface. grain.test.ts checks that every path
 * exists, so a moved file fails the docs tests instead of leaving a dead link.
 */
import type { TwinSources } from "./sources";

export const CHART_GRAIN: TwinSources = {
  web: ["web/src/lib/rollup.ts", "web/src/lib/useMeasurementSeries.ts", "web/src/lib/timeRange.ts"],
  android: ["android/app/src/main/java/com/dossiermd/ui/Rollup.kt", "android/app/src/main/java/com/dossiermd/ui/MeasurementsScreen.kt"],
  ios: ["ios/DossierMD/UI/Rollup.swift", "ios/DossierMD/Screens/MeasurementsScreen.swift"],
  server: ["app/services/hubs/grain.py"],
  tests: [
    "web/src/lib/rollup.test.ts",
    "web/src/lib/useMeasurementSeries.test.tsx",
    "tests/test_hub_grain.py",
    "android/app/src/test/java/com/dossiermd/TwinLogicTest.kt",
    "ios/DossierMDTests/TwinLogicTests.swift",
  ],
};
