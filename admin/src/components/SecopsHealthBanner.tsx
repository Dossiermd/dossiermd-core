import { useRef } from "react";
import { cx } from "@/components/ui";
import { secopsApi } from "@/lib/secopsApi";
import { formatLocal, formatUtc, SENSOR_NAME } from "@/lib/secopsLabels";
import { useLoad } from "@/lib/useLoad";
import { usePresencePoll } from "@/lib/usePresencePoll";

// Only a person keeps this polling (usePresencePoll's quiet limit), because a poll can refresh
// the session and renew the operator's idle deadline.
const POLL_MS = 60_000;

const alerts = (count: number, severity: string) => `${count} ${severity} alert${count === 1 ? "" : "s"}`;

function openAlerts(critical: number, high: number): string | null {
  const parts = [critical > 0 && alerts(critical, "critical"), high > 0 && alerts(high, "high")].filter(Boolean);
  return parts.length > 0 ? `${parts.join(" and ")} open.` : null;
}

function tickLine(tickAt: string | null): string {
  if (!tickAt) return "Security monitoring has stopped. No tick has run yet.";
  return `Security monitoring has stopped. Last tick ${formatUtc(tickAt)} (${formatLocal(tickAt)}).`;
}

function behindLine(checkedAt: string): string {
  return `Security status not checked since ${formatUtc(checkedAt)} (${formatLocal(checkedAt)}). The console checks again when you use it.`;
}

/** Every verdict is the server's: a browser clock is not evidence about the tick. */
export function SecopsHealthBanner() {
  const { data, error, loading, reload } = useLoad(() => secopsApi.health());
  // useLoad clears `error` as a retry starts, and a hidden banner reads as healthy, so the
  // failure holds until an answer arrives.
  const unreachable = useRef(false);
  if (error) unreachable.current = true;
  else if (!loading) unreachable.current = false;

  const off = data?.enabled === false;
  const { paused: behind } = usePresencePoll(reload, POLL_MS, { enabled: !off });

  const lines: string[] = [];
  let urgent = true;
  if (unreachable.current) {
    lines.push("Security status unknown. The console can't reach security monitoring, so don't read this as healthy.");
  } else if (data?.enabled) {
    if (data.tick_stale) lines.push(tickLine(data.tick_at));
    // A stale tick reads stale on every sensor, so the list would only repeat the line above.
    else if (data.blind_sensors.length > 0) {
      lines.push(`Not reporting as live: ${data.blind_sensors.map((id) => SENSOR_NAME[id] ?? id).join(", ")}.`);
    }
    const open = openAlerts(data.open_critical, data.open_high);
    if (open) lines.push(open);
    if (behind) lines.push(behindLine(data.generated_at));
    urgent = data.tick_stale || data.open_critical > 0;
  }
  if (lines.length === 0) return null;

  return (
    <div
      role="alert"
      className={cx(
        "border-b border-border px-4 py-2 text-sm font-medium sm:px-6",
        urgent
          ? "bg-destructive/15 text-red-800 dark:text-red-300"
          : "bg-amber-500/15 text-amber-800 dark:text-amber-300",
      )}
    >
      {lines.map((line) => (
        <p key={line}>{line}</p>
      ))}
    </div>
  );
}
