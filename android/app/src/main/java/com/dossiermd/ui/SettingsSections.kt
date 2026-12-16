package com.dossiermd.ui

// Presentation IDs only. Twins: web/src/lib/settingsSections.ts ↔ iOS UI/SettingsSections.swift.
internal data class SettingsSection(val id: String, val label: String)

internal val SETTINGS_SECTIONS = listOf(
    SettingsSection("profile", "Profile"),
    SettingsSection("family", "Family & access"),
    SettingsSection("formats", "Dates, times & units"),
    SettingsSection("appearance", "Appearance"),
    SettingsSection("features", "Choose features"),
    SettingsSection("notifications", "Notifications & reminders"),
    SettingsSection("data", "Your data"),
    SettingsSection("plan", "Plan"),
    SettingsSection("security", "Security & privacy"),
    SettingsSection("advanced", "Advanced"),
)

/** Callers retain the original argument so the legacy Email-in target can receive focus. */
internal fun settingsSectionForArg(value: String?): SettingsSection? =
    SETTINGS_SECTIONS.find { it.id == if (value == "email-in") "notifications" else value }
