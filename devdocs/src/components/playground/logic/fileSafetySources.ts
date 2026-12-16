import type { TwinSources } from "./sources";

/** Where the file-type classifier lives. fileSafety.test.ts checks that every path exists. */
export const FILE_SAFETY: TwinSources = {
  web: ["web/src/lib/fileSafety.ts"],
  android: ["android/app/src/main/java/com/dossiermd/ui/FileSafety.kt"],
  ios: ["ios/DossierMD/UI/FileSafety.swift"],
  server: ["app/services/file_safety.py"],
  tests: [
    "tests/fixtures/file_safety/goldens.json",
    "web/src/lib/fileSafety.test.ts",
    "tests/test_file_safety.py",
    "android/app/src/test/java/com/dossiermd/FileSafetyTest.kt",
    "ios/DossierMDTests/FileSafetyTests.swift",
  ],
};
