/**
 * Where the account date-and-time formatting lives, on every surface. accountFormat.test.ts
 * checks that every path exists, so a moved file fails the docs tests instead of leaving a dead
 * link.
 */
import type { TwinSources } from "./sources";

export const ACCOUNT_FORMAT: TwinSources = {
  web: ["web/src/lib/utils.ts", "web/src/lib/countryFormats.ts"],
  android: ["android/app/src/main/java/com/dossiermd/ui/DateFormat.kt", "android/app/src/main/java/com/dossiermd/ui/CountryFormats.kt"],
  ios: ["ios/DossierMD/UI/DateFormat.swift", "ios/DossierMD/UI/CountryFormats.swift"],
  server: ["app/services/render_preferences.py", "app/data/country_formats.v1.json"],
  tests: [
    "tests/fixtures/account_format_v1.json",
    "web/src/lib/countryFormats.test.ts",
    "tests/test_render_preferences.py",
    "android/app/src/test/java/com/dossiermd/TwinLogicTest.kt",
    "ios/DossierMDTests/TwinLogicTests.swift",
  ],
};
