// TWIN: Android ui/ApiKeysScreen.kt ↔ iOS Screens/ApiKeysScreen.swift.
export const API_USAGE_REFRESH_MS = 30_000;
export const API_USAGE_NOTE = "Refreshes every 30 seconds while open. Last-used times are rounded to the latest recorded use and can lag activity by up to a minute.";

export function apiUsageSummary(requests: number, errors: number): string {
  if (requests === 0) return "No requests yet";
  return `${requests} ${requests === 1 ? "request" : "requests"} in the last 30 days` +
    (errors > 0 ? ` · ${errors} ${errors === 1 ? "error" : "errors"}` : "");
}
