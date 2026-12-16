package com.dossiermd.ui

// Kept out of ScreenHarness.kt on purpose: that file holds top-level Roborazzi options that need
// Robolectric on the classpath, so a plain JUnit test touching TEST_FEATURE_FLAGS in ScreenHarness.kt
// died with NoClassDefFoundError (EntryFeedStateTest).

/** Deliberately allowed display domains for positive screen fixtures. Policy/missing-map tests
 * pass their own map; production Session requires resolved explicit true. */
val TEST_FEATURE_FLAGS = listOf(
    "assistant", "caregiver", "assessments", "episodes", "sleep", "nutrition", "journal",
    "medications", "supplements", "exercise", "exercise_classes", "treatments", "cycle",
    "intimacy_log", "pregnancy", "newborn", "growth", "condition_hubs", "documents", "labs",
    "immunizations", "travel", "screening", "care_team", "insurance", "family_history",
    "genetics", "connections", "reports", "year_review", "data_quality", "support",
    "measurements", "imaging_viewer", "lab_extraction", "voice", "public_api",
    "trigger_finder", "break_glass", "food_estimate", "food_estimate_photo", "archive_import", "integration_file_import",
).associateWith { true }
