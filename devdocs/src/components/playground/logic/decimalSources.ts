import type { TwinSources } from "./sources";

/**
 * Where the strict decimal parser lives. decimal.test.ts checks that every path exists. The
 * server has no copy: it receives numbers in JSON, never the text a person typed.
 */
export const DECIMAL_ENTRY: TwinSources = {
  web: ["web/src/lib/utils.ts", "web/src/components/DecimalInput.tsx"],
  android: ["android/app/src/main/java/com/dossiermd/ui/PersonScreen.kt", "android/app/src/main/java/com/dossiermd/ui/DecimalField.kt"],
  ios: ["ios/DossierMD/UI/MeasurementChart.swift", "ios/DossierMD/UI/DecimalField.swift"],
  server: [],
  tests: ["web/src/lib/parseNumber.test.ts", "android/app/src/test/java/com/dossiermd/TwinLogicTest.kt", "ios/DossierMDTests/TwinLogicTests.swift"],
};
