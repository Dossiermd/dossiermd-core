import { deviceDisplayRuntime, resolveFormatContext, setUserFormatPreferences, type DisplayRuntime } from "@/lib/utils";
import type { ArchiveDisplayFormat, BootPayload } from "./contract";

/** Whose country, zone and styles the copy reads in: the exporting user's snapshot, else (a CLI or
 *  operator archive, which has no signed-in user) the family owner's, which the manifest carries.
 *  An older archive has no styles, which reads as Automatic. */
export function archiveFormatSource(boot: BootPayload | null): ArchiveDisplayFormat | null {
  return boot?.viewer_context?.user ?? boot?.manifest.display_format ?? null;
}
export function viewerFormatContext(source: ArchiveDisplayFormat | null, runtime: DisplayRuntime) {
  return resolveFormatContext(source ?? {}, runtime);
}
export function initializeViewerFormat(source: ArchiveDisplayFormat | null, runtime: DisplayRuntime = deviceDisplayRuntime()): void {
  setUserFormatPreferences(source ?? {}, runtime);
}
