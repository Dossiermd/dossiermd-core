import { deviceDisplayRuntime, resolveFormatContext, setUserFormatPreferences, type DisplayRuntime } from "@/lib/utils";
import type { ViewerContext } from "./contract";

// v1 captures country/zone only. No account storage, network, or v2 snapshot semantics.
function legacyPreferences(context: ViewerContext | null) {
  return { country: context?.user.country, timezone: context?.user.timezone,
    date_style: "auto" as const, time_style: "auto" as const };
}
export function viewerFormatContext(context: ViewerContext | null, runtime: DisplayRuntime) {
  return resolveFormatContext(legacyPreferences(context), runtime);
}
export function initializeViewerFormat(context: ViewerContext | null, runtime: DisplayRuntime = deviceDisplayRuntime()): void {
  setUserFormatPreferences(legacyPreferences(context), runtime);
}
