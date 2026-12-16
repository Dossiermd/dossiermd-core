import { useQuery } from "@tanstack/react-query";
import { Check } from "lucide-react";
import { useContext, useState } from "react";
import { Button } from "@/components/ui/button";
import { Spinner } from "@/components/ui/feedback";
import { api, ApiError } from "@/lib/api";
import { useFeatureFlags } from "@/lib/featureFlags";
import { AUTHORIZE_URL_REFUSED, connectActionLabel, integrationFlagKey, retiredConnectNote, safeAuthorizeUrl } from "@/lib/integrations";
import { clearResume, saveResume } from "@/lib/onboardingResume";
import { OAUTH_PROVIDERS } from "@/pages/IntegrationsPage";
import { useAuth } from "@/providers/AuthProvider";
import { StarterRecapContext, StarterSavedContext } from "./contexts";
import type { FollowUpProps } from "./followUps";

/** Connect a watch, scale or health app. The connect hands the browser to the provider and back
 *  through the Integrations callback, so the resume marker (step + what was saved so far) is
 *  written first; the wizard then reopens on this step, which shows what is now connected. */
export function DeviceStep({ familyId, self, onDone }: FollowUpProps) {
  const { user } = useAuth();
  const flag = useFeatureFlags();
  const addRecap = useContext(StarterRecapContext);
  const getSaved = useContext(StarterSavedContext);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const integrations = useQuery({
    queryKey: ["integrations", familyId],
    queryFn: () => api.listIntegrations(familyId),
  });
  const mine = (integrations.data ?? []).filter((it) => it.member_id === self.id);
  // Only the plain-OAuth providers this account is offered; a retired connect is never listed.
  const offered = OAUTH_PROVIDERS.filter((p) => flag(integrationFlagKey(p.key)) && !retiredConnectNote(p.key, true));

  async function connect(provider: (typeof OAUTH_PROVIDERS)[number]) {
    if (busy) return;
    setBusy(provider.key);
    setError(null);
    // Leave a way back first: the wizard reopens on this step when the connect completes.
    if (user?.id) saveResume({ userId: user.id, step: "device", saved: getSaved() });
    try {
      const { authorize_url } = await api.oauthAuthorize(familyId, provider.key, self.id);
      const url = safeAuthorizeUrl(authorize_url);
      if (!url) throw new Error(AUTHORIZE_URL_REFUSED);
      sessionStorage.setItem("dm_oauth", JSON.stringify({ familyId, provider: provider.key, memberId: self.id }));
      window.location.href = url;
    } catch (err) {
      clearResume();
      setBusy(null);
      setError(err instanceof ApiError || (err instanceof Error && err.message === AUTHORIZE_URL_REFUSED)
        ? err.message : `Could not start connecting ${provider.name}.`);
    }
  }

  const nameOf = (key: string) => OAUTH_PROVIDERS.find((p) => p.key === key)?.name ?? key;
  const connected = mine.filter((it) => OAUTH_PROVIDERS.some((p) => p.key === it.provider));

  return (
    <div className="w-full space-y-3 text-left">
      {offered.length === 0 ? (
        <p className="text-sm text-muted-foreground">
          No devices are available to connect yet. You can add one later from Integrations.
        </p>
      ) : (
        <>
          <p className="text-sm text-muted-foreground">
            You'll go to the provider to approve, then come straight back here.
          </p>
          <ul className="space-y-2">
            {offered.map((p) => {
              const isConnected = mine.some((it) => it.provider === p.key);
              return (
                <li key={p.key} className="flex items-center justify-between gap-3 rounded-lg border p-3">
                  <div className="min-w-0">
                    <p className="text-sm font-medium">{p.name}</p>
                    <p className="text-xs text-muted-foreground">{p.subtitle}</p>
                    {isConnected && <p role="status" className="text-xs font-medium text-primary">Connected</p>}
                  </div>
                  <Button
                    variant="outline"
                    size="sm"
                    aria-label={`${connectActionLabel(integrations.data ?? [], p.key, self.id)} ${p.name}`}
                    disabled={busy !== null}
                    onClick={() => void connect(p)}
                  >
                    {busy === p.key && <Spinner className="size-4" />}
                    {connectActionLabel(integrations.data ?? [], p.key, self.id)}
                  </Button>
                </li>
              );
            })}
          </ul>
        </>
      )}
      {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
      {connected.length > 0 && (
        <Button
          className="w-full"
          onClick={() => {
            for (const it of connected) {
              addRecap({ kind: "device", id: it.id, label: `${nameOf(it.provider)} connected`, href: "/integrations" });
            }
            onDone();
          }}
        >
          <Check /> Continue
        </Button>
      )}
    </div>
  );
}
