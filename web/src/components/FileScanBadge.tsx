import { Badge } from "@/components/ui/badge";
import {
  FILE_UNAVAILABLE_ERROR,
  SCAN_BLOCKED_HINT,
  SCAN_PENDING_HINT,
  scanStatusLabel,
} from "@/lib/fileScan";

/**
 * THE one virus-check badge: "Checking file…" while pending, "Removed" when
 * blocked, nothing for any servable status. A missing original (`fileAvailable` false, a
 * metadata-only archive import) reads "Original not included" whatever its scan state.
 * Twin: Android `StatusTag` use / iOS `ScanStatusTag`.
 */
export function FileScanBadge({
  status,
  fileAvailable = true,
}: {
  status: string | null | undefined;
  fileAvailable?: boolean | null;
}) {
  const label = scanStatusLabel(status, fileAvailable);
  if (!label) return null;
  const missing = fileAvailable === false;
  const pending = !missing && status === "pending";
  const hint = missing ? FILE_UNAVAILABLE_ERROR : pending ? SCAN_PENDING_HINT : SCAN_BLOCKED_HINT;
  return (
    <Badge variant={pending || missing ? "secondary" : "destructive"} title={hint}>
      <span aria-live={pending ? "polite" : undefined}>{label}</span>
      <span className="sr-only">. {hint}</span>
    </Badge>
  );
}

/** The pending hint as visually hidden text, for a disabled control's `aria-describedby`. */
export function ScanPendingDescription({ id }: { id: string }) {
  return (
    <span id={id} className="sr-only">
      {SCAN_PENDING_HINT}
    </span>
  );
}
