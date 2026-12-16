import type { DateStyle, TimeStyle } from "./utils";

// Import candidates only. Never used by session hydration or the archive viewer.
// Twins: Android TokenStore.readLegacyFormatPreferences ↔ iOS TokenStore.readLegacyFormatPreferences.
export function readLegacyFormatPreferences(): { date_style: DateStyle; time_style: TimeStyle } | null {
  try {
    const date = localStorage.getItem("mm_date_style"), time = localStorage.getItem("mm_time_style");
    const date_style: DateStyle = ["dmy", "mdy", "ymd", "long"].includes(date ?? "") ? date as DateStyle : "auto";
    const time_style: TimeStyle = time === "h12" || time === "h24" ? time : "auto";
    return date_style === "auto" && time_style === "auto" ? null : { date_style, time_style };
  } catch { return null; }
}
export function discardLegacyFormatPreferences(): void {
  try { localStorage.removeItem("mm_date_style"); localStorage.removeItem("mm_time_style"); } catch { /* storage may be unavailable */ }
}
