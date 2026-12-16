import { useState } from "react";
import { Loader2, RefreshCw } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  UPDATE_REQUIRED_BODY_WEB,
  UPDATE_REQUIRED_CHECK_AGAIN,
  UPDATE_REQUIRED_CHECK_FAILED,
  UPDATE_REQUIRED_KEPT_NOTE,
  UPDATE_REQUIRED_RELOAD,
  UPDATE_REQUIRED_STILL,
  UPDATE_REQUIRED_TITLE,
} from "@/lib/clientSignal";
import { clearUpgradeRequired, readBelowFloor } from "@/lib/clientUpgrade";

/**
 * The canonical blocking "Update required" screen (ADR-0062), rendered by `App` instead of the
 * app while `useUpgradeRequired()` is set: signed in, signed out and on public link pages alike.
 * Twins: Android `ui/UpdateRequiredScreen.kt` ↔ iOS `Screens/UpdateRequiredScreen.swift`; every
 * string is from `tests/fixtures/client_signal_v1.json`.
 *
 * It only reloads or re-reads the public policy. It never signs out or clears anything.
 */
export function UpdateRequiredScreen({ reload = () => window.location.reload() }: { reload?: () => void }) {
  const [checking, setChecking] = useState(false);
  const [status, setStatus] = useState<string | null>(null);

  const checkAgain = async () => {
    setChecking(true);
    setStatus(null);
    const below = await readBelowFloor();
    setChecking(false);
    if (below === false) clearUpgradeRequired();
    else setStatus(below ? UPDATE_REQUIRED_STILL : UPDATE_REQUIRED_CHECK_FAILED);
  };

  return (
    <main className="flex min-h-screen flex-col items-center justify-center gap-4 bg-background p-8 text-center text-foreground">
      <div className="flex size-16 items-center justify-center rounded-full bg-secondary">
        <RefreshCw className="size-8 text-primary" aria-hidden="true" />
      </div>
      <h1 className="text-xl font-semibold">{UPDATE_REQUIRED_TITLE}</h1>
      <p className="max-w-sm text-sm text-muted-foreground">{UPDATE_REQUIRED_BODY_WEB}</p>
      <p className="max-w-sm text-sm text-muted-foreground">{UPDATE_REQUIRED_KEPT_NOTE}</p>
      <div className="flex flex-wrap items-center justify-center gap-2">
        <Button onClick={reload}>{UPDATE_REQUIRED_RELOAD}</Button>
        <Button variant="outline" onClick={checkAgain} disabled={checking}>
          {checking && <Loader2 className="mr-2 size-4 animate-spin motion-reduce:animate-none" aria-hidden="true" />}
          {UPDATE_REQUIRED_CHECK_AGAIN}
        </Button>
      </div>
      {/* Always mounted, so a screen reader hears the outcome when it lands. */}
      <p role="status" aria-live="polite" className="min-h-5 text-sm text-muted-foreground">{status}</p>
    </main>
  );
}
