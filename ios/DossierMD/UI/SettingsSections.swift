// Presentation IDs only. Twins: web/src/lib/settingsSections.ts ↔ Android ui/SettingsSections.kt.
struct SettingsSection: Equatable, Identifiable {
    let id: String
    let label: String
}

let SETTINGS_SECTIONS: [SettingsSection] = [
    SettingsSection(id: "profile", label: "Profile"),
    SettingsSection(id: "family", label: "Family & access"),
    SettingsSection(id: "formats", label: "Dates, times & units"),
    SettingsSection(id: "appearance", label: "Appearance"),
    SettingsSection(id: "features", label: "Choose features"),
    SettingsSection(id: "notifications", label: "Notifications & reminders"),
    SettingsSection(id: "data", label: "Your data"),
    SettingsSection(id: "plan", label: "Plan"),
    SettingsSection(id: "security", label: "Security & privacy"),
    SettingsSection(id: "advanced", label: "Advanced"),
]

/// Callers retain the original argument so the legacy Email-in target can receive focus.
func settingsSectionForArg(_ value: String?) -> SettingsSection? {
    SETTINGS_SECTIONS.first { $0.id == (value == "email-in" ? "notifications" : value) }
}
