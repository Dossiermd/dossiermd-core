import { ShieldCheck } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";
import { Button, buttonVariants } from "@/components/ui/button";
import { useMarkOnboarding, useOnboardingStatus } from "@/lib/onboarding";
import { useAuth } from "@/providers/AuthProvider";

/** A stolen password alone shouldn't open a health record. `mfa_enrolled` is
 *  strictly false, so an older server or a partial user shows nothing. The Security page is open
 *  to every role, so only the demo hides it. Android Today and iOS Today carry the twin card. */
export function MfaPromptCard() {
  const { user } = useAuth();
  const status = useOnboardingStatus("mfa_prompt");
  const mark = useMarkOnboarding();
  // Best-effort like every onboarding mark: "Not now" holds on screen even if the save failed.
  const [dismissed, setDismissed] = useState(false);
  if (!user || user.is_demo || user.mfa_enrolled !== false || status || dismissed) return null;
  return (
    <section aria-labelledby="mfa-prompt-title" className="flex flex-wrap items-center gap-4 rounded-[22px] border border-border bg-card p-4 sm:p-5">
      <ShieldCheck className="size-6 shrink-0 text-primary" aria-hidden="true" />
      <div className="min-w-0 flex-1 basis-60">
        <h2 id="mfa-prompt-title" className="font-serif text-[18px] font-semibold">Protect your health records</h2>
        <p className="text-sm text-muted-foreground">Add a passkey or authenticator app so a stolen password isn't enough.</p>
      </div>
      <div className="flex flex-wrap gap-2">
        <Link to="/security" className={buttonVariants({ size: "sm" })}>Set up</Link>
        <Button variant="ghost" size="sm" onClick={() => { setDismissed(true); void mark("mfa_prompt", "skipped"); }}>Not now</Button>
      </div>
    </section>
  );
}
