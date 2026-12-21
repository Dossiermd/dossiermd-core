import { deviceDisplayRuntime, resolveFormatContext, setUserFormatPreferences, type DisplayRuntime } from "@/lib/utils";
import type { ArchiveDisplayFormat, BootPayload } from "./contract";

// v1 captures country/zone only. No account storage, network, or v2 snapshot semantics.
function legacyPreferences(source: ArchiveDisplayFormat | null) {
  return { country: source?.country, timezone: source?.timezone,
    date_style: "auto" as const, time_style: "auto" as const };
}
/** Whose country and zone the copy reads in: the exporting user's snapshot, else (a CLI or
 *  operator archive, which has no signed-in user) the family owner's, which the manifest carries. */
export function archiveFormatSource(boot: BootPayload | null): ArchiveDisplayFormat | null {
  return boot?.viewer_context?.user ?? boot?.manifest.display_format ?? null;
}
export function viewerFormatContext(source: ArchiveDisplayFormat | null, runtime: DisplayRuntime) {
  return resolveFormatContext(legacyPreferences(source), runtime);
}
export function initializeViewerFormat(source: ArchiveDisplayFormat | null, runtime: DisplayRuntime = deviceDisplayRuntime()): void {
  setUserFormatPreferences(legacyPreferences(source), runtime);
}
