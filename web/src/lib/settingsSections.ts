// Presentation IDs only. Twins: Android ui/SettingsSections.kt ↔ iOS UI/SettingsSections.swift.
export const SETTINGS_SECTIONS = [
  { id: "profile", label: "Profile" },
  { id: "family", label: "Family & access" },
  { id: "formats", label: "Dates, times & units" },
  { id: "appearance", label: "Appearance" },
  { id: "features", label: "Choose features" },
  { id: "notifications", label: "Notifications & reminders" },
  { id: "data", label: "Your data" },
  { id: "plan", label: "Plan" },
  { id: "security", label: "Security & privacy" },
  { id: "advanced", label: "Advanced" },
] as const;

export type SettingsSectionId = (typeof SETTINGS_SECTIONS)[number]["id"];

/** Callers retain the original argument so the legacy Email-in target can receive focus. */
export function settingsSectionForArg(value: string | null): SettingsSectionId | null {
  return value === "email-in" ? "notifications" : SETTINGS_SECTIONS.find((s) => s.id === value)?.id ?? null;
}
