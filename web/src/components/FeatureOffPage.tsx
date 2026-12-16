import { EyeOff } from "lucide-react";
import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { toast } from "sonner";
import { EmptyState } from "@/components/ui/feedback";
import { Button } from "@/components/ui/button";
import { ApiError } from "@/lib/api";
import { HIDEABLE_FEATURES } from "@/lib/features";
import { useAuth } from "@/providers/AuthProvider";

/**
 * "This feature is switched off — here's how to turn it back on."
 *
 * Shown by `RequireFlag` when a route is unreachable because the USER hid it from their
 * own nav (Settings → Menu features), not because an operator switched the feature off.
 * The distinction is deliberate and essential:
 *
 * - An OPERATOR-disabled feature is meant to look ABSENT — the backend 404s it rather
 *   than 403ing (`app/deps.py` `require_flag`: "so a switched-off feature looks absent,
 *   not denied"), so naming it on its own route would advertise a feature the product
 *   doesn't have. `RequireFlag` keeps redirecting home in that case.
 * - A SELF-hidden feature is a personal declutter preference the user chose and can
 *   undo, so a silent bounce is just confusing. This panel names it and offers one tap
 *   to restore it.
 *
 * Twin: Android `FeatureOffPage` (ui/Common.kt), iOS `FeatureOffPage` (UI/Common.swift).
 * The wording is shared across all three — keep them in sync.
 */
export function FeatureOffPage({ flag }: { flag: string }) {
  const { setFeatureVisibility } = useAuth();
  const navigate = useNavigate();
  const [saving, setSaving] = useState(false);
  const registryLabel = HIDEABLE_FEATURES.find((f) => f.key === flag)?.label ?? "This feature";
  const label = flag === "cycle" ? "Cycle" : registryLabel;
  const title = flag === "cycle" ? "Cycle tracking is switched off" : `${label} is switched off`;

  async function unhide() {
    setSaving(true);
    try {
      if (!setFeatureVisibility) throw new Error("Settings owner unavailable");
      await setFeatureVisibility(flag, true);
    } catch (e) {
      toast.error(e instanceof ApiError ? e.message : "Could not save");
    } finally {
      setSaving(false);
    }
  }

  return (
    <EmptyState
      icon={<EyeOff aria-hidden="true" />}
      title={title}
      description="Nothing has been deleted. Turning it back on restores everything that was already logged."
      action={
        <div className="flex flex-col items-center gap-1">
          <Button onClick={unhide} disabled={saving}>
            {saving ? "Turning on…" : `Turn ${label} on`}
          </Button>
          <Button variant="ghost" onClick={() => navigate("/settings#features")} disabled={saving}>
            Manage features
          </Button>
        </div>
      }
    />
  );
}
