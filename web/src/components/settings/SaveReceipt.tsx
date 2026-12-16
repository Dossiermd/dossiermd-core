import { Button } from "@/components/ui/button";
import type { SavePhase } from "@/lib/settingsSave";
import type { SaveScope } from "./useSettingsSave";

export function SaveReceipt({ phase, scope, label, attemptLabel, retry }: {
  phase: SavePhase; scope: SaveScope; label: string; attemptLabel?: string; retry: () => unknown;
}) {
  const text = phase === "saving" ? "Saving…" : phase === "saved"
    ? scope === "device" ? "Saved on this device" : "Saved"
    : phase === "failed" ? "Couldn't save. Try again." : "";
  return <div className="mt-1 text-sm">
    <p role="status" aria-live="polite" aria-atomic="true">{text}</p>
    {phase === "failed" && attemptLabel !== undefined && <>
      <p>Retry: {attemptLabel}</p>
      <Button type="button" variant="outline" size="sm" onClick={retry}
        aria-label={`Retry ${label}: ${attemptLabel}`}>Try again</Button>
    </>}
  </div>;
}
