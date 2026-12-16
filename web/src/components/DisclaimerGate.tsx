import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Spinner } from "@/components/ui/feedback";
import { api, ApiError } from "@/lib/api";
import { useAuth } from "@/providers/AuthProvider";

/**
 * One-time, non-dismissible "informational only — not medical advice / not a medical device"
 * acknowledgment. Rendered over the authenticated app (in AppShell) on first load and stays
 * until the user accepts; acceptance is recorded server-side (User.disclaimer_acknowledged_at)
 * so it never reappears across devices. Intentionally NOT the shared Dialog (that always shows
 * a close button) — this gate must not be dismissable. Twin of Android `DisclaimerGate`.
 */
export function DisclaimerGate() {
  const { user, refreshUser } = useAuth();
  const [agreed, setAgreed] = useState(false);
  const [saving, setSaving] = useState(false);

  // Already acknowledged (or not loaded) → nothing to show.
  if (!user || user.disclaimer_acknowledged_at) return null;

  const accept = async () => {
    setSaving(true);
    try {
      await api.updateProfile({ acknowledge_disclaimer: true });
      await refreshUser();
    } catch (e) {
      toast.error(e instanceof ApiError ? e.message : "Could not save. Please try again.");
    } finally {
      // Always clear the spinner. On success the gate unmounts (user now acknowledged);
      // on failure the button re-enables so the user can retry — never an endless spinner.
      setSaving(false);
    }
  };

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-labelledby="disclaimer-title"
      className="fixed inset-0 z-[100] flex items-center justify-center bg-black/60 p-4 backdrop-blur-sm"
    >
      <div className="w-full max-w-md rounded-lg border bg-card p-6 shadow-xl">
        <h2 id="disclaimer-title" className="text-lg font-semibold">
          Before you start
        </h2>
        <p className="mt-2 text-sm text-muted-foreground">
          DossierMD is a personal health record-keeping tool. It is{" "}
          <strong className="text-foreground">not a medical device</strong> and does{" "}
          <strong className="text-foreground">
            not provide medical advice, diagnosis, or treatment
          </strong>
          . Reference ranges, categories, risk indicators, and screening scores are informational
          only and are not a substitute for professional care. Always consult a qualified
          healthcare professional for any medical decision, and contact your local emergency
          number in an emergency.
        </p>
        <label className="mt-4 flex items-start gap-2 text-sm">
          <input
            type="checkbox"
            checked={agreed}
            onChange={(e) => setAgreed(e.target.checked)}
            className="mt-0.5"
          />
          <span>
            I understand DossierMD does not provide medical advice and is not a substitute for
            professional care.
          </span>
        </label>
        <Button className="mt-4 w-full" disabled={!agreed || saving} onClick={accept}>
          {saving && <Spinner decorative className="size-4 text-primary-foreground" />}
          I understand — continue
        </Button>
      </div>
    </div>
  );
}
